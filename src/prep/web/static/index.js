"use strict";
// 첫 화면: 회의 종류 고르기 · 개요 입력 · 내 자료 목록
const EXAMPLES = {
  "fire-briefing": "○○동 아파트 주방 화재, 김치냉장고 주변 소훼 심함, 내일 10시 유관기관 합동 감식",
  "disaster-meeting": "태풍이 ○○시 쪽으로 북상 중, 내일 오전 중대본 1단계 회의",
};
const EXT_NOTE = {
  confirm: "뉴스 검색에 보낼 낱말은 보내기 전에 보여 드리고 허락을 받습니다. 사람 이름·번지·전화번호는 보내지 않습니다.",
  auto: "기상특보·재난문자 같은 공개 자료와 뉴스 검색을 함께 봅니다. 검색에는 재난 이름·지역 같은 공개 낱말만 보냅니다.",
};
const STATE = { running: "만드는 중", done: "완료", failed: "만들지 못함" };

let templates = [];
let disabledKinds = []; // 보안상 꺼 둔 회의 종류 — 보이기만, 고를 수 없음

function chosen() {
  const r = document.querySelector('input[name="kind"]:checked');
  return templates.find((t) => t.name === (r && r.value));
}

function showKindHelp() {
  const t = chosen();
  const ex = document.getElementById("example");
  ex.replaceChildren();
  if (t && EXAMPLES[t.name]) ex.append("예: ", el("q", { text: EXAMPLES[t.name] }));
  const note = document.getElementById("ext-note");
  note.hidden = !(t && EXT_NOTE[t.external_query]);
  note.textContent = t ? EXT_NOTE[t.external_query] || "" : "";
}

function renderKinds() {
  const box = document.getElementById("kinds");
  box.replaceChildren(
    ...templates.map((t, i) =>
      el("label", { class: "kind" },
        el("input", { type: "radio", name: "kind", value: t.name, checked: i === 0, onchange: showKindHelp }),
        el("b", { text: t.title }),
        el("span", { text: t.description || "" }))
    ),
    ...disabledKinds.map((t) =>
      el("label", { class: "kind off", title: t.notice },
        el("input", { type: "radio", name: "kind", value: t.name, disabled: true }),
        el("b", { text: t.title }),
        el("span", { class: "off-note", text: t.notice }))
    )
  );
  showKindHelp();
}

// 목록 오른쪽 휴지통: 지난 자료 지우기 (만드는 중에는 끝난 뒤에)
function trashIcon() {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  for (const d of ["M4 7h16", "M10 11v6", "M14 11v6", "M6 7l1 13h10l1-13", "M9 7V4h6v3"]) {
    const p = document.createElementNS(ns, "path");
    p.setAttribute("d", d);
    svg.append(p);
  }
  return svg;
}

function trashButton(d) {
  const running = d.status === "running";
  const label = running ? "만드는 중인 자료는 끝난 뒤에 지울 수 있습니다" : `이 자료 지우기 (${fmtTime(d.created_at)})`;
  return el("button", {
    type: "button", class: "trash", title: label, "aria-label": label, disabled: running,
    onclick: async (ev) => {
      const li = ev.currentTarget.closest("li");
      if (!confirm(`이 자료를 지울까요? 지우면 되돌릴 수 없습니다.\n\n${d.title} · ${fmtTime(d.created_at)}`)) return;
      try {
        await post(`/api/decks/${encodeURIComponent(d.id)}`, undefined, "DELETE");
        li.remove();
        if (!document.querySelector("#decks li")) loadDecks();
      } catch (e) {
        alert(e.message);
      }
    },
  }, trashIcon());
}

async function loadDecks() {
  const ul = document.getElementById("decks");
  try {
    const { decks } = await api("/api/decks");
    if (!decks.length) {
      ul.replaceChildren(el("li", {}, el("p", { class: "empty", text: "아직 만든 자료가 없습니다. 위에서 첫 자료를 만들어 보세요." })));
      return;
    }
    ul.replaceChildren(
      ...decks.map((d) =>
        el("li", {},
          el("a", { href: `/deck?id=${encodeURIComponent(d.id)}` },
            el("time", { datetime: d.created_at, text: fmtTime(d.created_at) }),
            el("span", { class: "ov" }, el("small", { text: d.title }), d.overview_head),
            el("span", { class: `state ${d.status}`, text: STATE[d.status] || d.status })),
          trashButton(d))
      )
    );
  } catch (e) {
    ul.replaceChildren(el("li", {}, el("p", { class: "empty", text: e.message })));
  }
}

document.getElementById("new-deck").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const err = document.getElementById("form-error");
  const btn = document.getElementById("make");
  err.textContent = "";
  const t = chosen();
  const overview = document.getElementById("overview").value.trim();
  if (!t) { err.textContent = "회의 종류를 골라 주세요."; return; }
  if (overview.length < 4) { err.textContent = "사건 개요를 한 줄 이상 적어 주세요."; return; }
  btn.disabled = true;
  try {
    const ask = !document.getElementById("no-ask").checked;
    const { id } = await post("/api/decks", { template: t.name, overview, ask });
    location.href = `/deck?id=${encodeURIComponent(id)}`;
  } catch (e) {
    err.textContent = e.message;
    btn.disabled = false;
  }
});

(async () => {
  const me = await initHeader();
  templates = me.templates;
  disabledKinds = me.disabled_templates || [];
  renderKinds();
  loadDecks();
})();
