const $ = s => document.querySelector(s);
const msg = (t, ok) => { $("#msg").textContent = t; $("#msg").className = "msg " + (ok ? "ok" : "err"); };
document.querySelectorAll("[data-go]").forEach(a => a.onclick = () => {
  $("#login").classList.toggle("hidden", a.dataset.go !== "login");
  $("#register").classList.toggle("hidden", a.dataset.go !== "register");
  msg("");
});
const detail = async r => { try { const d = (await r.json()).detail; return typeof d === "string" ? d : d?.reason || JSON.stringify(d); } catch { return r.statusText; } };
const ERR = { REGISTER_USER_ALREADY_EXISTS: "An account with this email already exists",
              REGISTER_USERNAME_ALREADY_EXISTS: "Username already taken",
              REGISTER_TERMS_NOT_ACCEPTED: "Please accept the terms of use" };
$("#login").onsubmit = async e => {
  e.preventDefault();
  const r = await fetch("/api/auth/login", { method: "POST", body: new URLSearchParams({ username: $("#l-email").value, password: $("#l-pass").value }) });
  if (r.ok) location.href = "/"; else msg(await detail(r));
};
$("#register").onsubmit = async e => {
  e.preventDefault();
  const r = await fetch("/api/auth/register", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email: $("#r-email").value, password: $("#r-pass").value, username: $("#r-user").value,
                           full_name: $("#r-name").value, note: $("#r-note").value, accept_terms: $("#r-terms").checked }) });
  if (r.ok) { msg("Request sent. You will be able to sign in once an administrator approves it.", true); e.target.reset(); }
  else { const d = await detail(r); msg(ERR[d] || d); }
};
