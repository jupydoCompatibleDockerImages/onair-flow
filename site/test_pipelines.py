#!/usr/bin/env python3
"""
End-to-end test of the installed service: signs in as a test administrator (enrolling two-factor authentication
like a new user), copies the example data into its folder and runs the pipelines one at a time through the GUI API.
Writes a Markdown report. Standard library only.

  test_pipelines.py <install dir> <report.md> [name ...]     (no names: every test)
"""
import base64, hashlib, hmac, http.cookiejar, json, os, secrets, shutil, ssl, struct, subprocess, sys, time
import urllib.error, urllib.parse, urllib.request
from pathlib import Path

INSTALL = Path(sys.argv[1]).resolve(); REPORT = Path(sys.argv[2]); ONLY = set(sys.argv[3:])
env = dict(l.split("=", 1) for l in (INSTALL / "onair.env").read_text().split() if "=" in l)
DATA = Path(env["ONAIR_DATA"]); PORT = env.get("ONAIR_PORT", "3000")
B = f"{'https' if env.get('ONAIR_TLS') or env.get('ONAIR_TLS_CERT') else 'http'}://127.0.0.1:{PORT}"
EMAIL, USER = "onair-test@example.com", "onairtest"
HOME = DATA / "users" / USER; X = DATA / "examples"
STATE = INSTALL / ".test_user.json"

ctx = ssl._create_unverified_context()          # our own self-signed certificate on localhost
jar = http.cookiejar.CookieJar()
op = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx), urllib.request.HTTPCookieProcessor(jar))


def call(path, form=None, js=None, method=None):
    data, headers = None, {}
    if js is not None:
        data, headers = json.dumps(js).encode(), {"Content-Type": "application/json"}
    elif form is not None:
        data = urllib.parse.urlencode(form).encode()
    req = urllib.request.Request(B + path, data, headers, method=method)
    try:
        with op.open(req, timeout=60) as r:
            body = r.read().decode() or "{}"
            return r.status, json.loads(body) if body.strip()[:1] in "[{" else body
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        try:
            return e.code, json.loads(body)
        except ValueError:
            return e.code, body


def totp(secret, t=None):
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    h = hmac.new(key, struct.pack(">Q", int((t or time.time()) // 30)), hashlib.sha1).digest()
    o = h[-1] & 15
    return f"{(struct.unpack('>I', h[o:o + 4])[0] & 0x7fffffff) % 1000000:06d}"


def sign_in():
    st = json.loads(STATE.read_text()) if STATE.exists() else {}
    if "password" not in st:
        st["password"] = secrets.token_urlsafe(18)
        inp = f"{EMAIL}\n{USER}\nOnAir test\n{st['password']}\n{st['password']}\n"
        subprocess.run(["docker", "exec", "-i", "onair-flow", "python", "manage.py", "create-admin"], input=inp, text=True,
                       capture_output=True)
        STATE.write_text(json.dumps(st)); STATE.chmod(0o600)
    cred = {"username": EMAIL, "password": st["password"]}
    code, r = call("/api/auth/login", cred)
    if code == 401 and r.get("detail") == "OTP_SETUP_REQUIRED":       # first sign-in: enrol the authenticator
        _, s = call("/api/auth/2fa/setup", js={"token": r["token"]})
        st["totp"] = s["secret"]; STATE.write_text(json.dumps(st))
        code, r = call("/api/auth/2fa/enable", js={"token": r["token"], "code": totp(s["secret"])})
        assert code == 200, r
    elif code == 401:
        time.sleep(31)                                                  # a fresh code, never a reused one
        code, r = call("/api/auth/login", {**cred, "otp": totp(st["totp"])})
    assert code in (200, 204), (code, r)
    call("/api/me/accept-terms", js={})


def copy_examples():
    """Pipelines write into their input folder: work on a private copy, as a user would."""
    for src, dst in ((X / "carngs", HOME / "carngs"),):
        if src.exists() and not dst.exists():
            shutil.copytree(src, dst)
    lib = HOME / "carngs" / "HTGTS" / "Data"
    if lib.exists() and not (lib / "libseqInfo.txt").exists():
        subprocess.run(["docker", "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}", "-v", f"{lib}:/Data",
                        "repbioinfo/htgts_pipeline_lts_v16", "python3", "/Algorithm/sample_sheetTolibInfo.py",
                        "/Data/HTGTS.xlsx", "/Data/libseqInfo.txt", "/Data/libseqInfo2.txt", "HTGTS_mouse"],
                       capture_output=True)


C = HOME / "carngs"
MODULES = [  # name, module id, values
    ("atacSeq", "carngs_atac_seq/atacSeq", {"genome": C / "Atac-seq/genome", "scratch": C / "Atac-seq/Data", "nThreads": "8"}),
    ("HTGTS_Full", "carngs_htgts/HTGTS_Full", {"fastq1": C / "HTGTS/Data/filtered_JT8572_S1_R1_001.fastq",
        "fastq2": C / "HTGTS/Data/filtered_JT8572_S1_R2_001.fastq", "expInfo": C / "HTGTS/Data/libseqInfo.txt",
        "expInfo2": C / "HTGTS/Data/libseqInfo2.txt", "outDir": C / "HTGTS/out", "configType": "HTGTS_mouse", "assembly": "mm9"}),
    ("sci_step1", "carngs_sci/sci_step1", {"scratch": C / "SCI/test_dataset", "sample_name": "H001AS8", "UMI_cutoff": "500"}),
    ("sci_step2", "carngs_sci/sci_step2", {"scratch": C / "SCI/test_dataset"}),
    ("detectseq", "carngs_detect_seq/detectSeq", {"genome": C / "Detect-seq/Genome", "scratch": C / "Detect-seq/Data",
        "outDir": C / "Detect-seq/out", "threshold": "3", "adapt1": "AGATCGGAAGAGCACACGT", "adapt2": "AGATCGGAAGAGCGTCGTG"}),
    ("wgs_pipeline", "carngs_wholegenomesequencing/wgs_pipeline", {"projectDir": C / "WholeGenomeSequencing/project",
        "configDir": C / "WholeGenomeSequencing/config", "config_file": "config.sh"}),
]
WORKFLOWS = [("onair_cell_line", "onair_cell_line_example.json"), ("rcasc2", "rcasc2_example.json"), ("docker4seq_v2", "bulk_rnaseq_example.json")]


def wait(job_id):
    while True:
        _, jobs = call("/api/jobs")
        j = next((j for j in jobs if j["id"] == job_id), {})
        if j.get("status") not in ("queued", "running"):
            return j.get("status", "?")
        time.sleep(60)


def report(line):
    with REPORT.open("a") as f:
        f.write(line + "\n")
    print(line, flush=True)


def main():
    sign_in(); copy_examples()
    REPORT.write_text(f"# Pipeline tests on {B} ({time.strftime('%Y-%m-%d %H:%M')})\n\n| Test | Result | Minutes |\n|---|---|---|\n")
    todo = [("module", n, m, v) for n, m, v in MODULES] + [("workflow", n, f, None) for n, f in WORKFLOWS]
    for kind, name, ref, vals in todo:
        if ONLY and name not in ONLY:
            continue
        t0 = time.time()
        if kind == "module":
            code, r = call("/api/run", js={"module": ref, "label": f"test {name}", "values": {k: str(v) for k, v in vals.items()}})
        else:
            _, wf = call(f"/api/workflows/example/{ref}")
            wf["name"] = f"test {name}"
            code, r = call("/api/workflows/run", js=wf)
        if code != 200:
            report(f"| {name} | not started: {str(r)[:120]} | - |"); continue
        st = wait(r["id"])
        report(f"| {name} | {st} | {int((time.time() - t0) / 60)} |")
        sign_in()                                    # the session lasts 12 h: renew it between long tests
    report("\nLogs: GUI > Job (user onairtest), or data/.onair/jobs/<job>.<node>.log")


main()
