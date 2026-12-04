"use strict";
// 덱 화면: 만드는 중이면 진행 단계(SSE), 끝나면 보고서 한 장. 근거 꼬리표 → 오른쪽 안내 → 샅샅 원본
const ROMAN = ["Ⅰ", "Ⅱ", "Ⅲ", "Ⅳ", "Ⅴ", "Ⅵ", "Ⅶ", "Ⅷ", "Ⅸ", "Ⅹ", "Ⅺ", "Ⅻ"];
const SERVER = { fire: "화재 샅샅", admin: "행정 샅샅" };
const STEP_ORDER = ["intake", "plan", "research", "compose", "verify"];
const CHECK_ORDER = ["검증 실패", "등급 확인", "섹션 제외", "자료 없음", "정보 부족", "서버 오류"];
const CHECK_HELP = {
  "검증 실패": "근거와 맞지 않아 본문에서 뺀 문장",
  "등급 확인": "넣을지 정해야 하는 자료",
  "섹션 제외": "찾았지만 이번 사건과 맞지 않아 쓰지 않은 자료",
  "자료 없음": "자료에서 확인되지 않은 섹션",
  "정보 부족": "개요에 없어서 채우지 못한 정보",
  "서버 오류": "자료를 받지 못한 곳",
};

const id = new URLSearchParams(location.search).get("id") || "";
const sheet = document.getElementById("sheet");
let me = null;
let evById = {};
let pressed = null;

// ───────── 진행 ─────────

function renderProgress(deck) {
  const steps = el("ol", { class: "steps", id: "steps" },
    STEP_ORDER.map((s) => el("li", { "data-stage": s }, el("span", { class: "label", text: me.stages[s] }),
      el("span", { class: "sub" }))));
  sheet.replaceChildren(
    head(deck),
    el("section", { class: "progress" },
      el("p", { id: "progress-lead", text: "자료를 만들고 있습니다. 이 화면을 닫아도 계속 만들어집니다." }),
      steps)
  );
  mark(deck.stage === "done" ? "verify" : deck.stage, "", 0, 0);
}

function mark(stage, section, i, n) {
  const idx = STEP_ORDER.indexOf(stage);
  document.querySelectorAll("#steps li").forEach((li, k) => {
    li.classList.toggle("done", idx > k);
    li.classList.toggle("now", idx === k);
    const sub = li.querySelector(".sub");
    if (idx !== k) { sub.replaceChildren(); return; }
    if (stage === "research" && n) {
      const pct = Math.round((Math.min(i + 1, n) / n) * 100);
      const fill = el("i");
      fill.style.width = `${pct}%`; // CSP: style 속성 대신 CSSOM
      sub.replaceChildren(`${section ? section + " — " : ""}질문 ${Math.min(i + 1, n)}/${n}`,
        el("span", { class: "bar" }, fill));
    } else if (stage === "compose" && section) {
      sub.textContent = section;
    } else {
      sub.replaceChildren();
    }
  });
}

function follow() {
  const es = new EventSource(`/api/decks/${encodeURIComponent(id)}/events`);
  es.onmessage = (m) => {
    const e = JSON.parse(m.data);
    if (e.stage === "done") { es.close(); load(); return; }
    if (e.stage === "failed") { es.close(); load(); return; }
    if (e.stage === "queued") {
      const lead = document.getElementById("progress-lead");
      if (lead && e.waiting) lead.textContent = `앞에 ${e.waiting}개 자료를 만드는 중이라 차례를 기다립니다.`;
      return;
    }
    mark(e.stage, e.section, e.i, e.n);
  };
  es.onerror = () => { es.close(); setTimeout(load, 3000); };
}

// ───────── 보고서 ─────────

function head(d) {
  const meta = el("p", { class: "doc-meta" },
    el("span", { text: `만든 때 ${fmtTime(d.created_at || new Date().toISOString())}` }),
    d.status === "done" && d.timings ? el("span", { text: `만드는 데 ${Math.round(Object.values(d.timings).reduce((a, b) => a + b, 0))}초` }) : null);
  return el("header", { class: "doc-head" },
    el("p", { class: "doc-kind", text: d.template_title }),
    el("h1", { class: "doc-title", text: d.overview }),
    meta,
    d.slots && d.slots.length ? el("ul", { class: "slots", "aria-label": "개요에서 뽑은 정보" },
      d.slots.map((s) => el("li", {}, el("b", { text: s.label }), s.value))) : null);
}

function chip(eid) {
  const e = evById[eid];
  if (!e) return null;
  return el("button", {
    class: `ev${e.tier === "R2" ? " r2" : ""}`, type: "button", "data-ev": eid,
    "aria-label": `근거 ${e.n}: ${e.title} ${e.page}쪽`, "aria-pressed": "false",
    onclick: (ev) => showEvidence(eid, ev.currentTarget), text: String(e.n),
  });
}

function sentence(x) {
  const cls = ["item", x.kind === "quote" ? "quote" : "", x.tier === "R2" ? "r2" : ""].join(" ").trim();
  return el("li", { class: cls },
    el("span", { class: "t", text: x.text }),
    x.marked ? el("span", { class: "tag", text: "AI 판독", title: "스캔 이미지에서 AI가 읽은 글자에 기댄 문장입니다. 원본으로 확인하세요." }) : null,
    x.evidence.map(chip));
}

function sectionBlock(no, title, body, extraClass = "") {
  return el("section", { class: extraClass },
    el("h2", {}, el("span", { class: "no", text: ROMAN[no] || String(no + 1) + "." }), title), body);
}

function renderDeck(d) {
  evById = Object.fromEntries(d.evidence.map((e) => [e.id, e]));
  let no = 0;
  const parts = [head(d)];
  if (d.status === "failed") {
    parts.push(el("div", { class: "failed-box" },
      el("p", { text: "자료를 끝까지 만들지 못했습니다. 아래는 멈추기 전까지 모은 내용입니다. 같은 개요로 다시 만들어 보세요." })));
  }
  parts.push(el("p", { class: "legend no-print" },
    el("span", {}, el("button", { class: "ev", type: "button", tabindex: "-1", "aria-hidden": "true", text: "1" }), " 근거 번호 — 누르면 원본 안내"),
    el("span", {}, el("span", { class: "qbar" }), "원문 그대로 인용"),
    el("span", {}, el("span", { class: "tag", text: "AI 판독" }), " 스캔에서 AI가 읽은 글자")));

  parts.push(sectionBlock(no++, "핵심 요약", d.summary.length
    ? el("ul", { class: "items summary" }, d.summary.map(sentence))
    : el("p", { class: "none", text: "요약할 문장이 없습니다. 아래 확인 필요를 보세요." })));

  for (const s of d.sections) {
    let body;
    if (s.kind === "live") {
      body = el("p", { class: "pending", text: "외부 실시간 자료(기상특보·재난문자·뉴스)는 다음 단계에서 붙습니다. 지금은 내부 자료만 담았습니다." });
    } else if (s.sentences.length) {
      body = el("ul", { class: "items" }, s.sentences.map(sentence));
    } else {
      body = el("p", { class: "none", text: s.status === "blocked" ? "필요한 정보가 개요에 없어 찾지 않았습니다." : s.empty_text });
    }
    parts.push(sectionBlock(no++, s.title, body));
  }

  if (d.check.length) {
    const groups = CHECK_ORDER.filter((k) => d.check.some((c) => c.kind === k));
    const sectionTitle = Object.fromEntries(d.sections.map((s) => [s.key, s.title]));
    parts.push(sectionBlock(no++, "확인 필요", el("div", { class: "check" },
      groups.map((k) => [
        el("p", { class: "kind-h", text: CHECK_HELP[k] || k }),
        el("ul", { class: "items" }, d.check.filter((c) => c.kind === k).map((c) =>
          el("li", { class: "item" },
            el("span", { class: "t", text: c.section && c.text !== sectionTitle[c.section] ? `${sectionTitle[c.section] || ""}: ${c.text}` : c.text }),
            el("span", { class: "why", text: c.reason }),
            c.evidence.map(chip)))),
      ]))));
  }

  parts.push(sectionBlock(no++, "출처", d.evidence.length
    ? el("ol", { class: "sources" }, d.evidence.map((e) =>
      el("li", { id: `src-${e.id}` },
        el("span", { class: "n", text: String(e.n) }),
        el("span", {}, el("a", { href: e.url, target: "_blank", rel: "noopener noreferrer", text: e.title || "(제목 없음)" }),
          el("span", { class: "src", text: ` ${e.page}쪽 · ${SERVER[e.server] || e.server}${e.ai_read ? " · AI 판독" : ""}` })))))
    : el("p", { class: "none", text: "본문에 쓴 근거가 없습니다." })));

  sheet.replaceChildren(...parts);
  document.getElementById("tools-panel").hidden = false;
  document.title = `PREP — ${d.template_title}`;
}

// ───────── 근거 안내 ─────────

function showEvidence(eid, btn) {
  const e = evById[eid];
  if (!e) return;
  if (pressed) pressed.setAttribute("aria-pressed", "false");
  pressed = btn;
  btn.setAttribute("aria-pressed", "true");
  document.getElementById("ev-head").textContent = `근거 ${e.n}`;
  document.getElementById("ev-title").textContent = e.title || "(제목 없음)";
  document.getElementById("ev-page").textContent = `${e.page}쪽`;
  document.getElementById("ev-server").textContent = SERVER[e.server] || e.server;
  document.getElementById("ev-kind").textContent = e.ai_read ? "AI 판독 (스캔 이미지)" : "원문 글자";
  document.getElementById("ev-open").href = e.url;
  const panel = document.getElementById("ev-panel");
  panel.hidden = false;
  document.getElementById("ev-open").focus({ preventScroll: true });
}

document.getElementById("ev-close").addEventListener("click", () => {
  document.getElementById("ev-panel").hidden = true;
  if (pressed) { pressed.setAttribute("aria-pressed", "false"); pressed.focus(); pressed = null; }
});
document.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape" && !document.getElementById("ev-panel").hidden) document.getElementById("ev-close").click();
});
document.getElementById("print").addEventListener("click", () => window.print());
document.getElementById("delete").addEventListener("click", async () => {
  if (!confirm("이 자료를 지울까요? 지우면 되돌릴 수 없습니다.")) return;
  await post(`/api/decks/${encodeURIComponent(id)}`, undefined, "DELETE");
  location.href = "/";
});

// ───────── 시작 ─────────

async function load() {
  let d;
  try {
    d = await api(`/api/decks/${encodeURIComponent(id)}`);
  } catch (e) {
    sheet.replaceChildren(el("p", { text: e.message }), el("p", {}, el("a", { href: "/", text: "처음 화면으로" })));
    return;
  }
  if (d.status === "running") {
    renderProgress(d);
    follow();
  } else {
    renderDeck(d);
  }
}

(async () => {
  me = await initHeader();
  load();
})();
