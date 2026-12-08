"""OnAir Flow — web GUI for .bala modules and workflows."""
from __future__ import annotations

import io
import json
import re
import os
import shutil
import subprocess
import tempfile
import time
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from fastapi.security import OAuth2PasswordRequestForm
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select

from fastapi_users.exceptions import InvalidPasswordException, UserAlreadyExists
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

from auth import (COOKIE_SECURE, REQUIRE_2FA, SECRET, User, UserCreate, UserRead, UserUpdate, backend, current_admin, current_user, fastapi_users,
                  save_service_settings, service_settings,
                  get_session, get_user_manager, init_db)
import batch as batchmod
from transfers import PART, Imports, Uploads
import baryon_addon
import twofa
from bala import BalaError, check_restricted_bala, parse
from engine import Engine

DATA_ROOT = Path(os.environ.get("ONAIR_DATA", "/data")).resolve()
CATALOG = Path(os.environ.get("ONAIR_CATALOG", "/opt/onair/catalog"))
WORKFLOWS = Path(os.environ.get("ONAIR_WORKFLOWS", "/opt/onair/workflows"))
STATIC = Path(__file__).parent / "static"
USER_MODULES = DATA_ROOT / ".onair" / "modules"          # uploaded by admins: shared with everyone
PRIVATE_MODULES = DATA_ROOT / ".onair" / "user_modules"  # uploaded by users: <username>/<name>.bala, owner only
USER_WORKFLOWS = DATA_ROOT / ".onair" / "workflows"
USERS_DIR = DATA_ROOT / "users"
SHARED_RO = [DATA_ROOT / "examples", DATA_ROOT / "shared"]   # readable by every user
for d in (USER_MODULES, PRIVATE_MODULES, USER_WORKFLOWS, USERS_DIR, *SHARED_RO):
    d.mkdir(parents=True, exist_ok=True)


@asynccontextmanager
async def lifespan(_):
    await init_db()
    yield

app = FastAPI(title="OnAir Flow", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
# brute-force protection on the public endpoints (slowapi, per client address)
limiter = Limiter(key_func=get_remote_address)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# browser security headers on every response (a response may set a stricter CSP of its own, e.g. /api/fs/view)
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
       "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'self'")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    h = resp.headers
    h.setdefault("Content-Security-Policy", CSP)
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("X-Frame-Options", "SAMEORIGIN")
    h.setdefault("Referrer-Policy", "same-origin")
    if COOKIE_SECURE:
        h.setdefault("Strict-Transport-Security", "max-age=31536000")
    return resp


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
    """Inputs must be readable by the user, outputs writable; parameters are free text.
    Paths are replaced in place by their checked absolute form, so the engine mounts exactly what was checked."""
    _check_module_access(module_id, user)
    b = get_module(module_id)
    # item names are case-insensitive (the parser lowercases them): normalise the keys first, so that no value can
    # skip the path check by being spelled differently
    for k in list(values or {}):
        if k != k.lower():
            values[k.lower()] = values.pop(k)
    for it in b.items:
        v = (values or {}).get(it.name, "")
        if it.kind == "parameter" or not v or v == "dummy" or it.name == "workdir":
            continue
        if any(c in v for c in ":,\n"):          # would change the meaning of a docker -v mount
            raise HTTPException(400, f"{it.name}: paths cannot contain ':' ',' or line breaks")
        values[it.name] = str(safe_path(v, user, write=it.is_output))


# ── auth endpoints ───────────────────────────────────────────────────────────
@app.post("/api/auth/login")
@limiter.limit("10/15minutes")
async def login(request: Request, credentials: OAuth2PasswordRequestForm = Depends(), otp: str = Form(""),
                manager=Depends(get_user_manager), strategy=Depends(backend.get_strategy)):
    """Password, then the second factor: a code of the authenticator app or a recovery code.
    Accounts without a second factor yet get a short-lived token to enrol (QR code) before any session."""
    user = await manager.authenticate(credentials)
    if user is None:
        raise HTTPException(400, "Wrong email or password")
    if not user.is_active:
        raise HTTPException(403, "Your account is waiting for approval by an administrator")
    if not user.totp_enabled:
        if REQUIRE_2FA:
            return JSONResponse({"detail": "OTP_SETUP_REQUIRED",
                                 "token": twofa.challenge_token(str(user.id), "setup", SECRET)}, status_code=401)
        return await backend.login(strategy, user)
    if not otp:
        return JSONResponse({"detail": "OTP_REQUIRED"}, status_code=401)
    step = twofa.verify_code(user.totp_secret, otp, user.totp_last)
    if step is not None:
        await manager.user_db.update(user, {"totp_last": step})
    else:
        rest = twofa.use_recovery_code(user.recovery_codes, otp)
        if rest is None:
            raise HTTPException(400, "Wrong or already used code")
        await manager.user_db.update(user, {"recovery_codes": rest})
    return await backend.login(strategy, user)


async def _setup_user(token: str, manager) -> User:
    uid = twofa.read_challenge(token, "setup", SECRET)
    user = await manager.user_db.get(__import__("uuid").UUID(uid)) if uid else None
    if user is None or not user.is_active or user.totp_enabled:
        raise HTTPException(400, "This sign-in has expired: sign in again")
    return user


@app.post("/api/auth/2fa/setup")
@limiter.limit("10/15minutes")
async def twofa_setup(request: Request, manager=Depends(get_user_manager)):
    """QR code of a new secret for the authenticator app (the account stays without 2FA until confirmed)."""
    user = await _setup_user((await request.json()).get("token", ""), manager)
    secret = twofa.new_secret()
    await manager.user_db.update(user, {"totp_secret": secret, "totp_last": 0})
    uri = twofa.provisioning_uri(secret, user.email)
    return {"qr": twofa.qr_data_uri(uri), "secret": secret}


@app.post("/api/auth/2fa/enable")
@limiter.limit("10/15minutes")
async def twofa_enable(request: Request, manager=Depends(get_user_manager), strategy=Depends(backend.get_strategy)):
    """Confirm the first code: 2FA is on, the recovery codes are shown once, the user is signed in."""
    body = await request.json()
    user = await _setup_user(body.get("token", ""), manager)
    step = twofa.verify_code(user.totp_secret, body.get("code", ""), 0)
    if step is None:
        raise HTTPException(400, "Wrong code: check the time of your phone and try again")
    codes, hashes = twofa.new_recovery_codes()
    await manager.user_db.update(user, {"totp_enabled": True, "totp_last": step, "recovery_codes": hashes})
    session = await backend.login(strategy, user)
    resp = JSONResponse({"recovery_codes": codes})
    for k, v in session.headers.items():
        if k.lower() == "set-cookie":
            resp.headers.append("set-cookie", v)
    return resp


@app.post("/api/auth/logout")
async def logout(user: User = Depends(current_user)):
    return await backend.transport.get_logout_response()


@app.post("/api/auth/register", response_model=UserRead, status_code=201)
@limiter.limit("5/hour")
async def register(request: Request, user_create: UserCreate, manager=Depends(get_user_manager)):
    """Same as the FastAPI-Users register route, with a rate limit."""
    try:
        return await manager.create(user_create, safe=True, request=request)
    except UserAlreadyExists:
        raise HTTPException(400, "REGISTER_USER_ALREADY_EXISTS")
    except InvalidPasswordException as e:
        raise HTTPException(400, {"code": "REGISTER_INVALID_PASSWORD", "reason": e.reason})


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


def usage_bytes(path: Path) -> int:
    try:
        r = subprocess.run(["du", "-sb", str(path)], capture_output=True, text=True, timeout=60)
        return int(r.stdout.split()[0]) if r.returncode == 0 and r.stdout else 0
    except (subprocess.TimeoutExpired, ValueError, IndexError):
        return 0


def limits(user: User) -> tuple[int, int]:
    return (max(1, user.max_jobs or 1), user.priority or 0)


def check_quota(user: User, extra_bytes: int = 0):
    if user.is_superuser:
        return
    used = usage_bytes(home(user)) + extra_bytes
    if used > (user.quota_gb or 0) * 1e9:
        now = (used - extra_bytes) / 1e9
        what = f"this would bring your data to {used / 1e9:.1f} GB" if extra_bytes else f"you are using {now:.1f} GB"
        raise HTTPException(413, f"storage quota exceeded: {what}, your quota is {user.quota_gb} GB. "
                                 "Delete some data or ask an administrator for more space")


def require_terms(user: User):
    if not user.is_superuser and user.terms_version != service_settings()["terms_version"]:
        raise HTTPException(403, "Please accept the current terms of use first")


@app.get("/api/admin/users")
async def admin_users(_: User = Depends(current_admin), session=Depends(get_session)):
    users = (await session.execute(select(User).order_by(User.is_active, User.created.desc()))).scalars().all()
    out = []
    for u in users:
        d = UserRead.model_validate(u).model_dump(mode="json")
        h = USERS_DIR / u.username
        d["usage_gb"] = round(usage_bytes(h) / 1e9, 2) if h.exists() else 0
        d["running"] = sum(1 for j in engine.jobs.values() if j.get("owner") == u.username and j["status"] == "running")
        d["queued"] = sum(1 for j in engine.jobs.values() if j.get("owner") == u.username and j["status"] == "queued")
        out.append(d)
    return out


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
    if body.get("reset_2fa"):              # lost phone: the user enrols again at the next sign-in
        u.totp_enabled, u.totp_secret, u.totp_last, u.recovery_codes = False, "", 0, ""
    if "plan" in body:
        if body["plan"] not in ("free", "premium"):
            raise HTTPException(400, "plan must be free or premium")
        st = service_settings()
        u.plan = body["plan"]
        u.max_jobs = st[f"{u.plan}_max_jobs"]
        u.priority = st["premium_priority"] if u.plan == "premium" else 0
        u.quota_gb = st[f"{u.plan}_quota_gb"]
    for k, lo, hi in (("max_jobs", 1, 100), ("priority", 0, 1000), ("quota_gb", 1, 100000)):
        if k in body:
            try:
                v = int(body[k])
            except (TypeError, ValueError):
                raise HTTPException(400, f"{k} must be a number")
            if not lo <= v <= hi:
                raise HTTPException(400, f"{k} must be between {lo} and {hi}")
            setattr(u, k, v)
    await session.commit()
    engine.set_limits(u.username, *limits(u))
    return {"ok": True}


def _delete_folder(path: Path):
    """Remove a user's folder; files written by containers belong to root, so use a container."""
    if not path.exists() or USERS_DIR not in path.resolve().parents:
        return
    subprocess.run(["docker", "run", "--rm", "-v", f"{path.parent}:/p", "alpine:3.20", "rm", "-rf", f"/p/{path.name}"],
                   capture_output=True, timeout=3600)


@app.delete("/api/admin/users/{uid}")
async def admin_delete(uid: str, delete_data: bool = False, admin: User = Depends(current_admin),
                       session=Depends(get_session)):
    u = await session.get(User, __import__("uuid").UUID(uid))
    if not u:
        raise HTTPException(404, "user not found")
    if u.id == admin.id:
        raise HTTPException(400, "you cannot delete yourself")
    name = u.username
    for j in list(engine.jobs.values()):
        if j.get("owner") == name and j["status"] in ("running", "queued"):
            engine.cancel(j["id"])
    await session.delete(u)
    await session.commit()
    if delete_data:
        _delete_folder(USERS_DIR / name)
        shutil.rmtree(USER_WORKFLOWS / name, ignore_errors=True)
    return {"ok": True, "data_deleted": delete_data}


@app.get("/api/admin/settings")
def get_settings(_: User = Depends(current_admin)):
    return service_settings()


@app.post("/api/admin/settings")
async def set_settings(req: Request, _: User = Depends(current_admin)):
    body = await req.json()
    clean = {}
    for k, v in body.items():
        if k in ("terms_version",):
            continue
        try:
            clean[k] = max(0, int(v))
        except (TypeError, ValueError):
            raise HTTPException(400, f"{k} must be a number")
    return save_service_settings(clean)


# ── terms of use ─────────────────────────────────────────────────────────────
TERMS_DIR = DATA_ROOT / ".onair" / "terms"
TERMS_DIR.mkdir(parents=True, exist_ok=True)


@app.get("/terms")
def terms_pdf():
    f = TERMS_DIR / f"terms_{service_settings()['terms_version']}.pdf"
    return FileResponse(f if f.exists() else STATIC / "terms_placeholder.pdf", media_type="application/pdf",
                        filename="OnAir_Flow_terms_of_use.pdf", content_disposition_type="inline")


@app.post("/api/admin/terms")
async def upload_terms(pdf: UploadFile = File(...), _: User = Depends(current_admin)):
    data = await pdf.read()
    if not data.startswith(b"%PDF"):
        raise HTTPException(400, "the terms of use must be a PDF file")
    version = time.strftime("%Y%m%d-%H%M%S")
    (TERMS_DIR / f"terms_{version}.pdf").write_bytes(data)
    s = service_settings()
    s["terms_version"] = version
    (DATA_ROOT / ".onair" / "service.json").write_text(json.dumps(s, indent=1))
    return {"version": version}


@app.post("/api/me/accept-terms")
async def accept_terms(user: User = Depends(current_user), session=Depends(get_session)):
    u = await session.get(User, user.id)
    u.terms_version, u.terms_accepted_at = service_settings()["terms_version"], time.time()
    await session.commit()
    return {"ok": True}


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
    st = service_settings()
    return {"data_root": str(DATA_ROOT), "home": str(home(user)), "docker": docker_ok,
            "user": user.username, "admin": user.is_superuser, "plan": user.plan, "max_jobs": user.max_jobs,
            "quota_gb": user.quota_gb, "usage_gb": round(usage_bytes(home(user)) / 1e9, 2),
            "terms_ok": user.is_superuser or user.terms_version == st["terms_version"], "terms_version": st["terms_version"]}


# ── module catalog ───────────────────────────────────────────────────────────
# pipelines installed from their own repositories by install.sh (e.g. CAR-NGS), kept outside this repo
EXT_CATALOG = DATA_ROOT / ".onair" / "catalog"


def _catalog_files(user: User | None = None) -> dict[str, Path]:
    """Module id -> .bala. With a user: the shared catalog plus that user's own uploads (mine/<username>/<name>);
    without one (the engine, after the request was checked): every module."""
    out = {}
    for base, prefix in ((CATALOG, ""), (EXT_CATALOG, ""), (USER_MODULES, "user/")):
        for f in sorted(base.rglob("*.bala")):
            out[prefix + str(f.relative_to(base).with_suffix(""))] = f
    owners = [PRIVATE_MODULES / user.username] if user else [d for d in PRIVATE_MODULES.iterdir() if d.is_dir()]
    for d in owners:
        for f in sorted(d.glob("*.bala")):
            out[f"mine/{d.name}/{f.stem}"] = f
    return out


def _check_module_access(module_id: str, user: User):
    """Uploaded modules are private: only their owner can see, run or export them."""
    parts = module_id.split("/")
    if parts[0] == "mine" and (len(parts) != 3 or parts[1] != user.username):
        raise HTTPException(404, "module not found")


def _group_info() -> dict[str, dict]:
    """group folder -> {"title", "parent"}; "parent" (optional) nests the group under a collection, e.g. CAR-NGS."""
    info = {"user": {"title": "Uploaded modules", "parent": ""}, "mine": {"title": "My modules", "parent": ""}}
    for f in [*CATALOG.glob("*/group.json"), *EXT_CATALOG.glob("*/group.json")]:
        g = json.loads(f.read_text())
        info[f.parent.name] = {"title": g.get("title", f.parent.name), "parent": g.get("parent", "")}
    return info


def _group_titles() -> dict[str, str]:
    return {k: v["title"] for k, v in _group_info().items()}


def get_module(module_id: str):
    f = _catalog_files().get(module_id)
    if not f:
        raise BalaError(f"module not found: {module_id}")
    b = parse(f.read_text(), str(f))
    b.restricted = module_id.startswith("mine/")   # a user's own upload: only a safe docker command may run
    return b


engine = Engine(DATA_ROOT, get_module, max_running=lambda: max(1, service_settings()["max_running_jobs"]))
engine.start_scheduler()
batches = batchmod.BatchManager(engine, DATA_ROOT / ".onair")
uploads = Uploads(DATA_ROOT / ".onair")
imports = Imports(DATA_ROOT / ".onair")


BARYON_LANGS = ["all", "python", "r", "bash", "nextflow", "streamflow", "galaxy"]


def _image_present(image: str) -> bool:
    return subprocess.run(["docker", "image", "inspect", image], capture_output=True).returncode == 0


@app.get("/api/modules")
def modules(user: User = Depends(current_user)):
    groups = _group_info()
    out = []
    for mid, f in _catalog_files(user).items():
        group = mid.split("/")[0] if "/" in mid else "other"
        g = groups.get(group, {"title": group, "parent": ""})
        meta = {"id": mid, "group": group, "group_title": g["title"], "group_parent": g["parent"]}
        try:
            b = parse(f.read_text(), str(f))
            out.append({**meta, "image_present": _image_present(b.image), **b.to_json()})
        except BalaError as e:
            out.append({**meta, "name": f.stem, "error": str(e), "items": []})
    return out


@app.post("/api/modules")
async def upload_module(bala: UploadFile = File(...), user: User = Depends(current_user)):
    """Admins add to the shared catalog; any other user adds a private module, kept in their own list.
    A .bala decides which docker command runs on the host, so a user's module may only use a plain
    'docker run' (no volumes, privileges or resource options: see bala.check_restricted)."""
    text = (await bala.read()).decode()
    ok, errors, warns = baryon_addon.validate(text)
    if not ok:
        raise HTTPException(400, "Not a valid .bala (Baryon): " + "; ".join(errors))
    try:
        b = parse(text, bala.filename or "module.bala")
        if not user.is_superuser:
            check_restricted_bala(b)
    except BalaError as e:
        raise HTTPException(400, str(e))
    if user.is_superuser:
        (USER_MODULES / f"{b.name}.bala").write_text(text)
        return {"id": f"user/{b.name}", "warnings": warns + b.warnings}
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", user.username) or user.username.startswith("."):
        raise HTTPException(400, "user name not usable as a folder name")
    d = PRIVATE_MODULES / user.username
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{b.name}.bala").write_text(text)
    return {"id": f"mine/{user.username}/{b.name}", "warnings": warns + b.warnings}


@app.delete("/api/modules")
def delete_module(id: str, user: User = Depends(current_user)):
    """Owners delete their own uploads; admins also the shared uploads (user/...). Built-in modules stay."""
    parts = id.split("/")
    if parts[0] == "mine":
        _check_module_access(id, user)
    elif not (parts[0] == "user" and user.is_superuser):
        raise HTTPException(403, "only your own uploaded modules can be deleted")
    f = _catalog_files(user).get(id)
    if not f:
        raise HTTPException(404, "module not found")
    f.unlink()
    return {"deleted": id}


@app.get("/api/modules/export")
def export_module(id: str, lang: str = "all", function: bool = False, user: User = Depends(current_user)):
    """Front ends generated by baryonlang (python, r, bash, nextflow, streamflow, galaxy)."""
    if lang not in BARYON_LANGS:
        raise HTTPException(400, f"lang must be one of {BARYON_LANGS}")
    f = _catalog_files(user).get(id)
    if not f:
        raise HTTPException(404, "module not found")
    with tempfile.TemporaryDirectory() as tmp:
        r = baryon_addon.generate(f, lang, tmp, function)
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
        if c.name.startswith(".onair") or c.name.endswith(PART) or (p == DATA_ROOT and not user.is_superuser):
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
    check_quota(user)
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


# ── resumable uploads and URL imports ────────────────────────────────────────
@app.post("/api/upload/init")
async def upload_init(req: Request, user: User = Depends(current_user)):
    body = await req.json()
    size = int(body.get("size", -1))
    if size < 0:
        raise HTTPException(400, "size missing")
    base = safe_path(body.get("dest", ""), user, write=True)
    rel = (body.get("relpath") or "").lstrip("/")
    if not rel or ".." in Path(rel).parts:
        raise HTTPException(400, "invalid file name")
    target = safe_path(str(base / rel), user, write=True)
    info = uploads.init(user.username, target, size)
    if not info["done"]:
        check_quota(user, size - info["offset"])
    return info


@app.put("/api/upload/{uid}")
async def upload_chunk(uid: str, request: Request, offset: int, user: User = Depends(current_user)):
    m = uploads.get(uid, user.username)
    if not m:
        raise HTTPException(404, "unknown upload: start it again")
    try:
        r = await uploads.append(m, offset, request.stream())
    except ValueError as e:
        raise HTTPException(400, str(e))
    if r.get("conflict"):
        raise HTTPException(409, json.dumps({"offset": r["offset"]}))
    return r


@app.post("/api/fs/import")
async def fs_import(req: Request, user: User = Depends(current_user)):
    body = await req.json()
    dest = safe_path(body.get("dest", ""), user, write=True)
    check_quota(user)
    free = max(0, (user.quota_gb or 0) * 1e9 - usage_bytes(home(user))) if not user.is_superuser else 1e15
    try:
        return imports.start(user.username, body.get("url", ""), dest, int(free))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/fs/imports")
def fs_imports(user: User = Depends(current_user)):
    return imports.list(None if user.is_superuser else user.username)[:50]


@app.post("/api/fs/delete")
def fs_delete(path: str = Form(...), user: User = Depends(current_user)):
    p = safe_path(path, user, write=True)
    if p in (home(user), DATA_ROOT, USERS_DIR) or p == home(user) / "runs":
        raise HTTPException(400, "this folder cannot be deleted")
    if not p.exists():
        raise HTTPException(404, "not found")
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
        if p.exists():   # files written by analysis containers belong to root
            subprocess.run(["docker", "run", "--rm", "-v", f"{p.parent}:/p", "alpine:3.20", "rm", "-rf", f"/p/{p.name}"],
                           capture_output=True, timeout=3600)
    else:
        try:
            p.unlink()
        except PermissionError:
            subprocess.run(["docker", "run", "--rm", "-v", f"{p.parent}:/p", "alpine:3.20", "rm", "-f", f"/p/{p.name}"],
                           capture_output=True, timeout=600)
    return {"ok": not p.exists()}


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
    require_terms(user)
    body = await req.json()
    try:
        check_values(body["module"], body.get("values", {}), user)
        check_quota(user)
        return engine.submit_module(body["module"], body.get("values", {}), body.get("label", ""), limits=limits(user),
                                    owner=user.username, run_root=home(user) / "runs")
    except BalaError as e:
        raise HTTPException(400, str(e))


@app.post("/api/workflows/run")
async def run_workflow(req: Request, user: User = Depends(current_user)):
    require_terms(user)
    wf = await req.json()
    try:
        if batchmod.placeholders(wf):
            raise HTTPException(400, "this workflow has {column} placeholders: run it as a batch")
        _check_workflow(wf, user)
        check_quota(user)
        return engine.submit_workflow(wf, owner=user.username, run_root=home(user) / "runs", limits=limits(user))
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
    require_terms(user)
    body = await req.json()
    rows = body.get("rows") or []
    if not rows:
        raise HTTPException(400, "no samples")
    try:
        check_quota(user)
        b = batches.submit(body["workflow"], rows, body.get("parallel", 2), user.username,
                           home(user) / "runs", lambda wf: _check_workflow(wf, user), limits=limits(user))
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
async def export_workflow(req: Request, lang: str = "all", function: bool = False, user: User = Depends(current_user)):
    """Baryon front ends of every module of a workflow, one folder per node, plus the workflow JSON."""
    if lang not in BARYON_LANGS:
        raise HTTPException(400, f"lang must be one of {BARYON_LANGS}")
    wf = await req.json()
    files = _catalog_files(user)
    buf = io.BytesIO()
    with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(buf, "w") as z:
        z.writestr("workflow.json", json.dumps(wf, indent=1))
        for n in wf.get("nodes", []):
            f = files.get(n["module"])
            if not f:
                raise HTTPException(400, f"module not found: {n['module']}")
            d = Path(tmp) / f"{n['id']}_{f.stem}"
            r = baryon_addon.generate(f, lang, d, function)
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
    out = []
    for j in engine.list():
        if _visible(j, user):
            d = {k: v for k, v in j.items() if k != "edges"}
            if j["status"] == "queued":
                d["queue_position"] = engine.queue_position(j["id"])
            out.append(d)
    return out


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
