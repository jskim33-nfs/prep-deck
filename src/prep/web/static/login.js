"use strict";
document.getElementById("login-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const err = document.getElementById("login-error");
  err.textContent = "";
  const res = await fetch("/api/login", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Prep": "1" },
    credentials: "same-origin",
    body: JSON.stringify({
      username: document.getElementById("username").value,
      password: document.getElementById("password").value,
    }),
  });
  if (res.ok) {
    location.href = "/";
    return;
  }
  const body = await res.json().catch(() => ({}));
  err.textContent = typeof body.detail === "string" ? body.detail : "로그인하지 못했습니다. 계정과 비밀번호를 확인하세요.";
});
