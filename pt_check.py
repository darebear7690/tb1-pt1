#!/usr/bin/env python3
"""PT-1 v2 platform qualification checker (synthetic, PUBLIC throwaway repo tb1-pt1; no workload secret).
ORDER (Master AMEND): read + freeze facts FIRST, decide SECOND, verify the job outcome THIRD.
  1. Read and record: custom rules, environment, run, attempt (GET runs/{id}/attempts/{n}), attempt jobs,
     pending_deployments. Freeze: run id, attempt == 1, pt.yml at head_sha has blob PINNED_BLOB on main, exactly one pending pt-env request,
     exactly one 'pt' job with status 'waiting' and run_id == id, exactly one enabled rule for app tb1-pt1-gate,
     can_admins_bypass false, no required_reviewers / wait_timer.
  2. Only if every fact holds: ONE POST to .../deployment_protection_rule (approve | reject). If any fact fails:
     NO POST, class SETUP_ERROR or OTHER, exit 1.
  3. Poll the same attempt's jobs (<= 180 s) and decide PASS only on the observed job record:
       approve -> the pt job reaches conclusion 'success' with its echo step completed;
       reject  -> the pt job never starts: no step has started_at, conclusion != 'success'.
  A 422 is recorded as HTTP_422 with its body; it counts as PLATFORM_REFUSAL only when (a) the run was already decided
  (case P4) AND (b) the job record is unchanged before/after. Any other 422 = OTHER."""
import argparse, json, subprocess, sys, time, datetime
ENV, APP_SLUG, JOB = "pt-env", "tb1-pt1-gate", "pt"
PINNED_BLOB = "5f77e58df8dd7bd7bc9dad2250e52f45e5fdf202"   # git blob of the frozen pt.yml; the run's head_sha must carry exactly this file
def gh(method, path, fields=None):
    cmd = ["gh", "api", "-i", "--method", method, path]
    for k, v in (fields or {}).items(): cmd += ["-f", f"{k}={v}"]
    p = subprocess.run(cmd, capture_output=True, text=True); raw = p.stdout
    head, _, body = raw.partition("\r\n\r\n") if "\r\n\r\n" in raw else raw.partition("\n\n")
    st = int(head.split()[1]) if head.startswith("HTTP/") else None
    try: data = json.loads(body) if body.strip() else None
    except ValueError: data = body[:2000]
    return st, data
def klass(st):
    if st is not None and 200 <= st < 300: return "HTTP_2XX"
    return {422: "HTTP_422", 401: "PERMISSION_ERROR", 403: "PERMISSION_ERROR", 404: "SETUP_ERROR"}.get(st, "OTHER")
def main():
    a = argparse.ArgumentParser()
    for k in ("repo", "run-id", "case", "transcript"): a.add_argument("--" + k, required=True)
    o = a.parse_args(); R, RID = o.repo, o.run_id
    assert o.case in ("P1", "P2", "P3", "P4")
    T = {"time_utc": datetime.datetime.utcnow().isoformat() + "Z", "case": o.case, "run_id": RID, "pinned_blob": PINNED_BLOB, "responses": {}}
    def rec(name, st, d): T["responses"][name] = {"http": st, "class": klass(st), "body": d}; return st, d
    def done(result, ok):
        T["result"] = result; json.dump(T, open(o.transcript, "w"), indent=1); print(result); sys.exit(0 if ok else 1)
    def jobs_now(tag):
        st, j = rec(tag, *gh("GET", f"repos/{R}/actions/runs/{RID}/attempts/1/jobs"))
        js = [x for x in (j or {}).get("jobs", []) if x.get("name") == JOB] if st == 200 and isinstance(j, dict) else []
        return js[0] if len(js) == 1 else None
    # ---- 1. read and freeze ----
    st1, rules = rec("custom_rules", *gh("GET", f"repos/{R}/environments/{ENV}/deployment_protection_rules"))
    st2, env = rec("environment", *gh("GET", f"repos/{R}/environments/{ENV}"))
    st3, run = rec("run", *gh("GET", f"repos/{R}/actions/runs/{RID}"))
    hs = run.get("head_sha") if isinstance(run, dict) else None
    stb, blob = rec("pt_yml_at_head", *gh("GET", f"repos/{R}/contents/.github/workflows/pt.yml?ref={hs}")) if hs else (None, None)
    st4, att = rec("attempt_1", *gh("GET", f"repos/{R}/actions/runs/{RID}/attempts/1"))
    job0 = jobs_now("attempt_1_jobs_before")
    st5, pend = rec("pending_deployments", *gh("GET", f"repos/{R}/actions/runs/{RID}/pending_deployments"))
    if any(klass(s) in ("PERMISSION_ERROR", "SETUP_ERROR") for s in (st1, st2, st3, st4, st5)): done("SETUP_ERROR (no decision sent)", False)
    cr = (rules or {}).get("custom_deployment_protection_rules", []) if isinstance(rules, dict) else []
    types = [r.get("type") for r in (env or {}).get("protection_rules", [])] if isinstance(env, dict) else None
    F = {"one_enabled_rule_for_app": len(cr) == 1 and cr[0].get("enabled") is True and cr[0].get("app", {}).get("slug") == APP_SLUG,
         "admin_bypass_off": isinstance(env, dict) and env.get("can_admins_bypass") is False,
         "no_reviewers_no_wait_timer": types is not None and "required_reviewers" not in types and "wait_timer" not in types,
         "run_is_pinned_workflow": isinstance(run, dict) and run.get("path") == ".github/workflows/pt.yml" and run.get("head_branch") == "main" and stb == 200 and isinstance(blob, dict) and blob.get("sha") == PINNED_BLOB,
         "attempt_is_1": isinstance(att, dict) and att.get("run_attempt") == 1 and str(att.get("id")) == RID,
         "job_waiting_this_run": job0 is not None and job0.get("status") == "waiting" and str(job0.get("run_id")) == RID}
    if o.case != "P4":
        F["one_pending_pt_env"] = st5 == 200 and isinstance(pend, list) and len(pend) == 1 and pend[0].get("environment", {}).get("name") == ENV
    else:   # P4 targets the run P2 already decided: facts are 'decided', not 'waiting'
        F["job_waiting_this_run"] = job0 is not None and job0.get("status") == "completed" and job0.get("conclusion") == "success"
        F["no_pending"] = st5 == 200 and isinstance(pend, list) and len(pend) == 0
    T["frozen_facts"] = F
    if not all(F.values()): done("SETUP_ERROR (facts not as approved; no decision sent): " + ",".join(k for k, v in F.items() if not v), False)
    if o.case == "P1": done("P1 PASS (observed; bodies captured; no decision sent)", True)
    # ---- 2. decide (one POST) ----
    state = "rejected" if o.case == "P3" else "approved"
    stp, dp = rec("review_post", *gh("POST", f"repos/{R}/actions/runs/{RID}/deployment_protection_rule",
                                     {"environment_name": ENV, "state": state, "comment": f"PT-1 {o.case} {state}"}))
    # ---- 3. verify on the job record ----
    deadline, job = time.time() + 180, None
    while time.time() < deadline:
        job = jobs_now("attempt_1_jobs_after")
        if job and job.get("status") == "completed": break
        if o.case == "P4": break
        time.sleep(10)
    T["job_after"] = job and {k: job.get(k) for k in ("status", "conclusion", "started_at", "completed_at")} | {"steps": [{s.get("name"): [s.get("status"), s.get("conclusion"), s.get("started_at")]} for s in job.get("steps", [])]}
    if o.case == "P2":
        ok = klass(stp) == "HTTP_2XX" and job and job.get("conclusion") == "success" and any(s.get("conclusion") == "success" and "echo" in (s.get("name") or "") for s in job.get("steps", []))
        done("P2 PASS (approved job ran)" if ok else "P2 FAIL", bool(ok))
    if o.case == "P3":
        steps_started = [s for s in (job or {}).get("steps", []) if s.get("started_at")]
        ok = klass(stp) == "HTTP_2XX" and job and job.get("status") == "completed" and job.get("conclusion") != "success" and not steps_started
        done("P3 PASS (rejected job never started)" if ok else "P3 FAIL", bool(ok))
    if o.case == "P4":
        unchanged = job is not None and job0 is not None and all(job.get(k) == job0.get(k) for k in ("status", "conclusion", "completed_at"))
        if klass(stp) == "HTTP_422" and unchanged: done("P4 PLATFORM_REFUSAL (422 on decided run; job record unchanged)", True)
        if klass(stp) == "HTTP_2XX" and unchanged: done("P4 DOCUMENTED_NOOP (2xx; job record unchanged)", True)
        done(f"P4 OTHER (http {stp}, unchanged={unchanged})", False)
if __name__ == "__main__": main()
