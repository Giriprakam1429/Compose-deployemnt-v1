"use strict";
const $ = id => document.getElementById(id);
let csrf = "", mode = "login";

function showMessage(text, isError = false) {
  $("message").textContent = text;
  $("message").classList.toggle("error", isError);
  $("message").hidden = !text;
}

async function api(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (options.method && options.method !== "GET") headers.set("X-CSRF-Token", csrf);
  const response = await fetch("/api" + path, { ...options, headers, credentials: "same-origin", cache: "no-store" });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || "Request failed (" + response.status + ").");
  if (data.csrf) csrf = data.csrf;
  return data;
}

function chooseMode(next) {
  mode = next;
  const registering = mode === "register";
  $("login-tab").classList.toggle("active", !registering);
  $("register-tab").classList.toggle("active", registering);
  $("auth-title").textContent = registering ? "Create your account" : "Welcome back";
  $("name-field").hidden = !registering;
  $("name").required = registering;
  $("password").minLength = registering ? 8 : 1;
  $("password").autocomplete = registering ? "new-password" : "current-password";
  $("auth-submit").textContent = registering ? "Create account" : "Sign in";
  showMessage("");
}

function formatSize(bytes) {
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1048576) return (bytes / 1024).toFixed(1) + " KB";
  return (bytes / 1048576).toFixed(1) + " MB";
}

function renderFiles(files) {
  $("file-count").textContent = files.length;
  $("total-size").textContent = formatSize(files.reduce((sum, f) => sum + f.size, 0));
  $("empty").hidden = files.length > 0;
  $("file-table").hidden = !files.length;
  const rows = $("file-list");
  rows.replaceChildren();
  for (const file of files) {
    const row = document.createElement("tr");
    for (const value of [file.name, formatSize(file.size), new Date(file.created_at).toLocaleString()]) {
      const cell = document.createElement("td");
      cell.textContent = value;
      row.append(cell);
    }
    const action = document.createElement("td"), link = document.createElement("a");
    link.href = "/api/files/" + encodeURIComponent(file.id) + "/download";
    link.className = "download";
    link.textContent = "Download";
    action.append(link);
    row.append(action);
    rows.append(row);
  }
}

async function refreshFiles() {
  const data = await api("/files");
  renderFiles(data.files);
}

async function renderSession(user) {
  $("auth").hidden = !!user;
  $("dashboard").hidden = !user;
  $("logout").hidden = !user;
  if (user) {
    $("welcome").textContent = "Hello, " + user.name;
    $("user-email").textContent = user.email;
    await refreshFiles();
  } else {
    renderFiles([]);
    $("auth-form").reset();
    $("upload-form").reset();
    chooseMode("login");
  }
}

$("login-tab").addEventListener("click", () => chooseMode("login"));
$("register-tab").addEventListener("click", () => chooseMode("register"));
$("auth-form").addEventListener("submit", async event => {
  event.preventDefault();
  const button = $("auth-submit");
  button.disabled = true;
  showMessage("");
  try {
    const data = await api("/" + mode, {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({name: $("name").value, email: $("email").value, password: $("password").value})
    });
    $("password").value = "";
    await renderSession(data.user);
  } catch (error) { showMessage(error.message, true); }
  finally { button.disabled = false; }
});

$("upload-form").addEventListener("submit", async event => {
  event.preventDefault();
  const file = $("file-input").files[0];
  if (!file) return;
  if (file.size > 10 * 1024 * 1024) return showMessage("Maximum file size is 10 MiB.", true);
  const button = $("upload-submit");
  button.disabled = true;
  showMessage("Uploading…");
  const data = new FormData();
  data.append("file", file);
  try {
    await api("/files", {method:"POST", body:data});
    $("upload-form").reset();
    await refreshFiles();
    showMessage("File uploaded successfully.");
  } catch (error) { showMessage(error.message, true); }
  finally { button.disabled = false; }
});

$("refresh").addEventListener("click", async () => {
  try { await refreshFiles(); showMessage(""); }
  catch (error) { showMessage(error.message, true); }
});

$("logout").addEventListener("click", async () => {
  try {
    const data = await api("/logout", {method:"POST"});
    await renderSession(data.user);
    showMessage("Signed out.");
  } catch (error) { showMessage(error.message, true); }
});

(async function init() {
  try {
    const data = await api("/session");
    await renderSession(data.user);
    $("auth-submit").disabled = false;
  } catch (error) { showMessage("Unable to connect: " + error.message + " Refresh to retry.", true); }
})();
