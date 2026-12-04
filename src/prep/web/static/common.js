"use strict";
// 공통: API 호출(로그인 만료 → 로그인 화면), 상단 사용자·로그아웃, 글자 넣기
async function api(path, opts = {}) {
  const res = await fetch(path, { credentials: "same-origin", ...opts });
  if (res.status === 401) {
    location.href = "/login";
    throw new Error("로그인이 필요합니다.");
  }
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof body.detail === "string" ? body.detail : "요청이 처리되지 않았습니다.");
  return body;
}

function post(path, data, method = "POST") {
  return api(path, {
    method,
    headers: { "Content-Type": "application/json", "X-Prep": "1" },
    body: data === undefined ? undefined : JSON.stringify(data),
  });
}

// 요소 만들기 (글자는 항상 textContent — 자료 글이 HTML로 해석되지 않게)
function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") e.className = v;
    else if (k === "text") e.textContent = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid === null || kid === undefined || kid === false) continue;
    e.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return e;
}

function fmtTime(iso) {
  const d = new Date(iso);
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getMonth() + 1}월 ${d.getDate()}일 ${p(d.getHours())}:${p(d.getMinutes())}`;
}

async function initHeader() {
  const me = await api("/api/me");
  document.getElementById("user").textContent = me.username;
  document.getElementById("logout").addEventListener("click", async () => {
    await post("/api/logout");
    location.href = "/login";
  });
  return me;
}
