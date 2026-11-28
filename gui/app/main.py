"""OnAir Flow — web GUI for .bala modules and workflows."""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import tempfile
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from fastapi.security import OAuth2PasswordRequestForm
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select

from auth import (User, UserCreate, UserRead, UserUpdate, backend, current_admin, current_user, fastapi_users,
                  get_session, get_user_manager, init_db, limiter)
import batch as batchmod
from bala import BalaError, parse
from engine import Engine

DATA_ROOT = Path(os.environ.get("ONAIR_DATA", "/data")).resolve()
CATALOG = Path(os.environ.get("ONAIR_CATALOG", "/opt/onair/catalog"))
WORKFLOWS = Path(os.environ.get("ONAIR_WORKFLOWS", "/opt/onair/workflows"))
STATIC = Path(__file__).parent / "static"
USER_MODULES = DATA_ROOT / ".onair" / "modules"
USER_WORKFLOWS = DATA_ROOT / ".onair" / "workflows"
USERS_DIR = DATA_ROOT / "users"
SHARED_RO = [DATA_ROOT / "examples", DATA_ROOT / "shared"]   # readable by every user
for d in (USER_MODULES, USER_WORKFLOWS, USERS_DIR, *SHARED_RO):
    d.mkdir(parents=True, exist_ok=True)


@asynccontextmanager
async def lifespan(_):
    await init_db()
    yield

app = FastAPI(title="OnAir Flow", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


# ── users, homes and path permissions ────────────────────────────────────────
def home(user: User) -> Path:
    h = USERS_DIR / user.username
    (h / "runs").mkdir(parents=True, exist_ok=True)
    return h


def roots(user: User, write: bool) -> list[Path]:
    if user.is_superuser:
        return [DATA_ROOT]
    return [home(user)] if write else [home(user), *SHARED_RO]


def allowed(p: Path, user: User, write: bool) -> bool:
    return any(p == r or r in p.parents for r in roots(user, write))


def safe_path(path: str, user: User, write: bool = False) -> Path:
    p = Path(path) if path.startswith("/") else home(user) / path
    p = p.resolve()
    if DATA_ROOT not in p.parents and p != DATA_ROOT or not allowed(p, user, write):
        raise HTTPException(403, "path not allowed: " + str(p))
    if ".onair" in p.relative_to(DATA_ROOT).parts and not user.is_superuser:
        raise HTTPException(403, "path not allowed")
    return p


def check_values(module_id: str, values: dict, user: User):
    """Inputs must be readable by the user, outputs writable; parameters are free text."""
    b = get_module(module_id)
    for it in b.items:
        v = (values or {}).get(it.name, "")
        if it.kind == "parameter" or not v or v == "dummy" or it.name == "workdir":
            continue
        safe_path(v, user, write=it.is_output)


# ── auth endpoints ───────────────────────────────────────────────────────────
@app.post("/api/auth/login")
async def login(request: Request, credentials: OAuth2PasswordRequestForm = Depends(),
                manager=Depends(get_user_manager), strategy=Depends(backend.get_strategy)):
    limiter.check(request, credentials.username)
    user = await manager.authenticate(credentials)
    if user is None:
        limiter.failed(request, credentials.username)
        raise HTTPException(400, "Wrong email or password")
    if not user.is_active:
        raise HTTPException(403, "Your account is waiting for approval by an administrator")
    return await backend.login(strategy, user)


@app.post("/api/auth/logout")
async def logout(user: User = Depends(current_user)):
    return await backend.transport.get_logout_response()


app.include_router(fastapi_users.get_register_router(UserRead, UserCreate), prefix="/api/auth", tags=["auth"])


@app.get("/api/me", response_model=UserRead)
async def me(user: User = Depends(current_user)):
    return user


@app.post("/api/me/password")
async def change_password(req: Request, user: User = Depends(current_user), manager=Depends(get_user_manager)):
    body = await req.json()
    ok, _ = manager.password_helper.verify_and_update(body.get("current", ""), user.hashed_password)
    if not ok:
        raise HTTPException(400, "the current password is wrong")
    await manager.update(UserUpdate(password=body.get("new", "")), user, safe=True)
    return {"ok": True}


@app.get("/api/admin/users", response_model=list[UserRead])
async def admin_users(_: User = Depends(current_admin), session=Depends(get_session)):
    return (await session.execute(select(User).order_by(User.is_active, User.created.desc()))).scalars().all()


@app.post("/api/admin/users/{uid}")
async def admin_update(uid: str, req: Request, admin: User = Depends(current_admin), session=Depends(get_session)):
    body = await req.json()
    u = await session.get(User, __import__("uuid").UUID(uid))
    if not u:
        raise HTTPException(404, "user not found")
    if u.id == admin.id and (body.get("is_active") is False or body.get("is_superuser") is False):
        raise HTTPException(400, "you cannot deactivate or demote yourself")
    for k in ("is_active", "is_superuser"):
        if k in body:
            setattr(u, k, bool(body[k]))
    await session.commit()
    return {"ok": True}


@app.delete("/api/admin/users/{uid}")
async def admin_delete(uid: str, admin: User = Depends(current_admin), session=Depends(get_session)):
    u = await session.get(User, __import__("uuid").UUID(uid))
    if not u:
        raise HTTPException(404, "user not found")
    if u.id == admin.id:
        raise HTTPException(400, "you cannot delete yourself")
    await session.delete(u)
    await session.commit()
    return {"ok": True}   # the user's folder is kept on disk


# ── pages ────────────────────────────────────────────────────────────────────
@app.get("/", response_class=HTMLResponse)
def index():
    return (STATIC / "index.html").read_text()


@app.get("/login", response_class=HTMLResponse)
def login_page():
    return (STATIC / "login.html").read_text()


@app.get("/api/info")
def info(user: User = Depends(current_user)):
    docker_ok = subprocess.run(["docker", "info"], capture_output=True).returncode == 0
    return {"data_root": str(DATA_ROOT), "home": str(home(user)), "docker": docker_ok,
            "user": user.username, "admin": user.is_superuser}


# ── module catalog ───────────────────────────────────────────────────────────
def _catalog_files() -> dict[str, Path]:
    out = {}
    for base, prefix in ((CATALOG, ""), (USER_MODULES, "user/")):
        for f in sorted(base.rglob("*.bala")):
            out[prefix + str(f.relative_to(base).with_suffix(""))] = f
    return out


def _group_titles() -> dict[str, str]:
    titles = {"user": "Uploaded modules"}
    for f in CATALOG.glob("*/group.json"):
        titles[f.parent.name] = json.loads(f.read_text()).get("title", f.parent.name)
    return titles


def get_module(module_id: str):
    f = _catalog_files().get(module_id)
    if not f:
        raise BalaError(f"module not found: {module_id}")
    return parse(f.read_text(), str(f))


engine = Engine(DATA_ROOT, get_module)
batches = batchmod.BatchManager(engine, DATA_ROOT / ".onair")


BARYON_LANGS = ["all", "python", "r", "bash", "nextflow", "streamflow", "galaxy"]


def _image_present(image: str) -> bool:
    return subprocess.run(["docker", "image", "inspect", image], capture_output=True).returncode == 0


@app.get("/api/modules")
def modules(_: User = Depends(current_user)):
    titles = _group_titles()
    out = []
    for mid, f in _catalog_files().items():
        group = mid.split("/")[0] if "/" in mid else "other"
        try:
            b = parse(f.read_text(), str(f))
            out.append({"id": mid, "group": group, "group_title": titles.get(group, group),
                        "image_present": _image_present(b.image), **b.to_json()})
        except BalaError as e:
            out.append({"id": mid, "group": group, "group_title": titles.get(group, group),
                        "name": f.stem, "error": str(e), "items": []})
    return out


@app.post("/api/modules")
async def upload_module(bala: UploadFile = File(...), _: User = Depends(current_admin)):
    """Admins only: a .bala decides which docker command runs on the host."""
    text = (await bala.read()).decode()
    try:
        b = parse(text, bala.filename or "module.bala")
    except BalaError as e:
        raise HTTPException(400, str(e))
    (USER_MODULES / f"{b.name}.bala").write_text(text)
    return {"id": f"user/{b.name}", "warnings": b.warnings}


@app.get("/api/modules/export")
def export_module(id: str, lang: str = "all", function: bool = False, _: User = Depends(current_user)):
    """Front ends generated by baryonlang (python, r, bash, nextflow, streamflow, galaxy)."""
    if lang not in BARYON_LANGS:
        raise HTTPException(400, f"lang must be one of {BARYON_LANGS}")
    f = _catalog_files().get(id)
    if not f:
        raise HTTPException(404, "module not found")
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copy(f, tmp)
        cmd = ["baryon", f.name, "-l", lang, "-w"] + (["-f"] if function else [])
        r = subprocess.run(cmd, cwd=tmp, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if r.returncode != 0:
            raise HTTPException(500, r.stdout + r.stderr)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for p in Path(tmp).rglob("*"):
                if p.is_file():
                    z.write(p, p.relative_to(tmp))
    buf.seek(0)
    return StreamingResponse(buf, media_type="application/zip",
                             headers={"Content-Disposition": f'attachment; filename="{f.stem}_{lang}.zip"'})


# ── file system ──────────────────────────────────────────────────────────────
@app.get("/api/fs")
def fs_list(path: str = "", user: User = Depends(current_user)):
    p = safe_path(path or str(home(user)), user)
    if not p.is_dir():
        raise HTTPException(404, "not a directory")
    entries = []
    for c in sorted(p.iterdir(), key=lambda c: (not c.is_dir(), c.name.lower())):
        if c.name.startswith(".onair") or (p == DATA_ROOT and not user.is_superuser):
            continue
        try:
            st = c.stat()
        except OSError:
            continue
        entries.append({"name": c.name, "path": str(c), "dir": c.is_dir(), "size": st.st_size, "mtime": st.st_mtime})
    parent = p.parent if p != DATA_ROOT and allowed(p.parent, user, False) else None
    return {"path": str(p), "parent": str(parent) if parent else None, "entries": entries,
            "writable": allowed(p, user, True)}


@app.get("/api/fs/roots")
def fs_roots(user: User = Depends(current_user)):
    if user.is_superuser:
        return [{"name": "all data", "path": str(DATA_ROOT)}, {"name": "my folder", "path": str(home(user))}]
    return [{"name": "my folder", "path": str(home(user))}] + \
           [{"name": r.name + " (read-only)", "path": str(r)} for r in SHARED_RO]


@app.post("/api/fs/mkdir")
def fs_mkdir(path: str = Form(...), user: User = Depends(current_user)):
    p = safe_path(path, user, write=True)
    p.mkdir(parents=True, exist_ok=True)
    return {"path": str(p)}


@app.post("/api/fs/upload")
async def fs_upload(dest: str = Form(...), files: list[UploadFile] = File(...), relpaths: str = Form("[]"),
                    user: User = Depends(current_user)):
    """Upload files or whole folders; relpaths keeps the folder structure (webkitRelativePath)."""
    base = safe_path(dest, user, write=True)
    rels = json.loads(relpaths)
    saved = []
    for i, f in enumerate(files):
        rel = (rels[i] if i < len(rels) and rels[i] else f.filename or f"file{i}").lstrip("/")
        target = safe_path(str(base / rel), user, write=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "wb") as out:
            shutil.copyfileobj(f.file, out, length=8 << 20)
        saved.append(str(target))
    return {"saved": saved}


@app.get("/api/fs/download")
def fs_download(path: str, user: User = Depends(current_user)):
    p = safe_path(path, user)
    if p.is_file():
        return FileResponse(p, filename=p.name)
    if p.is_dir():
        tmp = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
        shutil.make_archive(tmp.name[:-4], "zip", p)
        return FileResponse(tmp.name, filename=f"{p.name}.zip")
    raise HTTPException(404, "not found")


@app.get("/api/fs/view")
def fs_view(path: str, user: User = Depends(current_user)):
    """Serve a file inline (reports, images, text) in a sandbox: it cannot script the GUI."""
    p = safe_path(path, user)
    if not p.is_file():
        raise HTTPException(404, "not found")
    return FileResponse(p, headers={"Content-Security-Policy": "sandbox; default-src 'none'; img-src data: 'self'; style-src 'unsafe-inline'"})


# ── jobs & workflows ─────────────────────────────────────────────────────────
def _visible(job: dict, user: User) -> bool:
    return user.is_superuser or job.get("owner") == user.username


def _get_job(job_id: str, user: User) -> dict:
    j = engine.jobs.get(job_id)
    if not j or not _visible(j, user):
        raise HTTPException(404, "job not found")
    return j


@app.post("/api/run")
async def run_module(req: Request, user: User = Depends(current_user)):
    body = await req.json()
    try:
        check_values(body["module"], body.get("values", {}), user)
        return engine.submit_module(body["module"], body.get("values", {}), body.get("label", ""),
                                    owner=user.username, run_root=home(user) / "runs")
    except BalaError as e:
        raise HTTPException(400, str(e))


@app.post("/api/workflows/run")
async def run_workflow(req: Request, user: User = Depends(current_user)):
    wf = await req.json()
    try:
        if batchmod.placeholders(wf):
            raise HTTPException(400, "this workflow has {column} placeholders: run it as a batch")
        _check_workflow(wf, user)
        return engine.submit_workflow(wf, owner=user.username, run_root=home(user) / "runs")
    except BalaError as e:
        raise HTTPException(400, str(e))


def _check_workflow(wf: dict, user: User):
    for n in wf["nodes"]:
        check_values(n["module"], n.get("values", {}), user)
    for e in wf.get("edges", []):
        if ".." in Path(e.get("subpath") or "").parts:
            raise HTTPException(400, "invalid subpath")


# ── batch runs (one workflow per sample) ─────────────────────────────────────
@app.post("/api/batch/scan")
async def batch_scan(req: Request, user: User = Depends(current_user)):
    body = await req.json()
    folder = safe_path(body.get("folder", ""), user)
    if not folder.is_dir():
        raise HTTPException(400, "not a folder")
    try:
        rows = batchmod.scan_folder(folder, body.get("regex", ""), bool(body.get("recursive")))
    except (ValueError, __import__("re").error) as e:
        raise HTTPException(400, str(e))
    return {"rows": rows}


@app.post("/api/batch/sheet")
async def batch_sheet(req: Request, _: User = Depends(current_user)):
    try:
        return {"rows": batchmod.parse_sheet((await req.json()).get("text", ""))}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/batch/run")
async def batch_run(req: Request, user: User = Depends(current_user)):
    body = await req.json()
    rows = body.get("rows") or []
    if not rows:
        raise HTTPException(400, "no samples")
    try:
        b = batches.submit(body["workflow"], rows, body.get("parallel", 2), user.username,
                           home(user) / "runs", lambda wf: _check_workflow(wf, user))
    except (ValueError, BalaError) as e:
        raise HTTPException(400, str(e))
    return {"id": b["id"]}


def _get_batch(bid: str, user: User) -> dict:
    b = batches.batches.get(bid)
    if not b or not _visible(b, user):
        raise HTTPException(404, "batch not found")
    return b


@app.get("/api/batches")
def list_batches(user: User = Depends(current_user)):
    return sorted(({"id": b["id"], "name": b["name"], "status": b["status"], "created": b["created"],
                    "n": len(b["rows"]), "counts": batches.counts(b), "owner": b["owner"]}
                   for b in batches.batches.values() if _visible(b, user)), key=lambda x: -x["created"])


@app.get("/api/batches/{bid}")
def get_batch(bid: str, user: User = Depends(current_user)):
    b = _get_batch(bid, user)
    return {**{k: v for k, v in b.items() if k != "workflow"}, "counts": batches.counts(b)}


@app.post("/api/batches/{bid}/cancel")
def cancel_batch(bid: str, user: User = Depends(current_user)):
    _get_batch(bid, user)
    batches.cancel(bid)
    return {"ok": True}


@app.post("/api/batches/{bid}/retry")
def retry_batch(bid: str, user: User = Depends(current_user)):
    _get_batch(bid, user)
    try:
        batches.retry(bid)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


def _wf_dir(user: User) -> Path:
    d = USER_WORKFLOWS / user.username
    d.mkdir(parents=True, exist_ok=True)
    return d


@app.get("/api/workflows")
def list_workflows(user: User = Depends(current_user)):
    out = []
    for base, kind in ((WORKFLOWS, "example"), (_wf_dir(user), "saved")):
        for f in sorted(base.glob("*.json")):
            try:
                wf = json.loads(f.read_text())
            except json.JSONDecodeError:
                continue
            out.append({"file": f.name, "kind": kind, "name": wf.get("name", f.stem),
                        "description": wf.get("description", "")})
    return out


@app.get("/api/workflows/{kind}/{fname}")
def get_workflow(kind: str, fname: str, user: User = Depends(current_user)):
    base = WORKFLOWS if kind == "example" else _wf_dir(user)
    f = base / Path(fname).name
    if not f.exists():
        raise HTTPException(404, "not found")
    wf = json.loads(f.read_text())
    # example workflows reference inputs relative to the data root
    for n in wf.get("nodes", []):
        for k, v in (n.get("values") or {}).items():
            if isinstance(v, str) and v.startswith("$DATA/"):
                n["values"][k] = str(DATA_ROOT / v[6:])
    return wf


@app.post("/api/workflows/export")
async def export_workflow(req: Request, lang: str = "all", function: bool = False, _: User = Depends(current_user)):
    """Baryon front ends of every module of a workflow, one folder per node, plus the workflow JSON."""
    if lang not in BARYON_LANGS:
        raise HTTPException(400, f"lang must be one of {BARYON_LANGS}")
    wf = await req.json()
    files = _catalog_files()
    buf = io.BytesIO()
    with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(buf, "w") as z:
        z.writestr("workflow.json", json.dumps(wf, indent=1))
        for n in wf.get("nodes", []):
            f = files.get(n["module"])
            if not f:
                raise HTTPException(400, f"module not found: {n['module']}")
            d = Path(tmp) / f"{n['id']}_{f.stem}"
            d.mkdir()
            shutil.copy(f, d)
            cmd = ["baryon", f.name, "-l", lang, "-w"] + (["-f"] if function else [])
            r = subprocess.run(cmd, cwd=d, capture_output=True, text=True, stdin=subprocess.DEVNULL)
            if r.returncode != 0:
                raise HTTPException(500, f"{f.stem}: {r.stdout}{r.stderr}")
            for p in d.rglob("*"):
                if p.is_file():
                    z.write(p, p.relative_to(tmp))
    buf.seek(0)
    name = "".join(c if c.isalnum() or c in "-_" else "_" for c in wf.get("name", "workflow"))
    return StreamingResponse(buf, media_type="application/zip",
                             headers={"Content-Disposition": f'attachment; filename="{name}_{lang}.zip"'})


@app.post("/api/workflows/save")
async def save_workflow(req: Request, user: User = Depends(current_user)):
    wf = await req.json()
    name = "".join(c if c.isalnum() or c in "-_" else "_" for c in wf.get("name", "workflow"))
    (_wf_dir(user) / f"{name}.json").write_text(json.dumps(wf, indent=1))
    return {"file": f"{name}.json"}


@app.get("/api/jobs")
def jobs(user: User = Depends(current_user)):
    return [{k: v for k, v in j.items() if k != "edges"} for j in engine.list() if _visible(j, user)]


@app.get("/api/jobs/{job_id}")
def job(job_id: str, user: User = Depends(current_user)):
    return _get_job(job_id, user)


@app.get("/api/jobs/{job_id}/log", response_class=PlainTextResponse)
def job_log(job_id: str, node: str = "", offset: int = 0, user: User = Depends(current_user)):
    _get_job(job_id, user)
    if node and not node.replace("_", "").isalnum():
        raise HTTPException(400, "bad node id")
    p = engine.node_log_path(job_id, node) if node else engine.log_path(job_id)
    if not p.exists():
        return ""
    with open(p, "rb") as fh:
        fh.seek(offset)
        return fh.read().decode(errors="replace")


@app.post("/api/jobs/{job_id}/cancel")
def job_cancel(job_id: str, user: User = Depends(current_user)):
    _get_job(job_id, user)
    engine.cancel(job_id)
    return {"ok": True}


@app.exception_handler(401)
async def unauthorized(request: Request, exc):
    if request.url.path.startswith("/api/"):
        return PlainTextResponse("Unauthorized", status_code=401)
    return RedirectResponse("/login")
