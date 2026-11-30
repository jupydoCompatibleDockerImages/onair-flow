const $ = s => document.querySelector(s);
const msg = (t, ok) => { $("#msg").textContent = t; $("#msg").className = "msg " + (ok ? "ok" : "err"); };
const show = id => { ["login", "register", "otp", "setup", "recovery"].forEach(f => $("#" + f).classList.toggle("hidden", f !== id)); msg(""); };
document.querySelectorAll("[data-go]").forEach(a => a.onclick = () => show(a.dataset.go));
let setupToken = "";
const detail = async r => { try { const d = (await r.json()).detail; return typeof d === "string" ? d : d?.reason || JSON.stringify(d); } catch { return r.statusText; } };
const ERR = { REGISTER_USER_ALREADY_EXISTS: "An account with this email already exists",
              REGISTER_USERNAME_ALREADY_EXISTS: "Username already taken",
              REGISTER_TERMS_NOT_ACCEPTED: "Please accept the terms of use" };
const signIn = async otp => {
  const r = await fetch("/api/auth/login", { method: "POST",
    body: new URLSearchParams({ username: $("#l-email").value, password: $("#l-pass").value, otp: otp || "" }) });
  if (r.ok) { location.href = "/"; return; }
  let d = {}; try { d = await r.clone().json(); } catch {}
  if (d.detail === "OTP_REQUIRED") { show("otp"); $("#o-code").focus(); return; }
  if (d.detail === "OTP_SETUP_REQUIRED") {
    setupToken = d.token;
    const s = await fetch("/api/auth/2fa/setup", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ token: setupToken }) });
    if (!s.ok) { msg(await detail(s)); return; }
    const q = await s.json();
    $("#s-qr").src = q.qr; $("#s-secret").textContent = q.secret.match(/.{1,4}/g).join(" ");
    show("setup"); $("#s-code").focus(); return;
  }
  msg(await detail(r));
};
$("#login").onsubmit = e => { e.preventDefault(); signIn(""); };
$("#otp").onsubmit = e => { e.preventDefault(); signIn($("#o-code").value); };
$("#setup").onsubmit = async e => {
  e.preventDefault();
  const r = await fetch("/api/auth/2fa/enable", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ token: setupToken, code: $("#s-code").value }) });
  if (!r.ok) { msg(await detail(r)); return; }
  $("#r-codes").textContent = (await r.json()).recovery_codes.join("\n");
  show("recovery");
};
$("#r-done").onclick = () => { location.href = "/"; };
$("#register").onsubmit = async e => {
  e.preventDefault();
  const r = await fetch("/api/auth/register", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email: $("#r-email").value, password: $("#r-pass").value, username: $("#r-user").value,
                           full_name: $("#r-name").value, note: $("#r-note").value, accept_terms: $("#r-terms").checked }) });
  if (r.ok) { msg("Request sent. You will be able to sign in once an administrator approves it.", true); e.target.reset(); }
  else { const d = await detail(r); msg(ERR[d] || d); }
};
