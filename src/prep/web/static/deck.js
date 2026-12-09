"use strict";
// 덱 화면: 만드는 중이면 진행 단계(SSE), 끝나면 보고서 한 장. 근거 꼬리표 → 오른쪽 안내 → 샅샅 원본
const ROMAN = ["Ⅰ", "Ⅱ", "Ⅲ", "Ⅳ", "Ⅴ", "Ⅵ", "Ⅶ", "Ⅷ", "Ⅸ", "Ⅹ", "Ⅺ", "Ⅻ"];
const SERVER = { fire: "화재 샅샅", admin: "행정 샅샅" };
const STEP_ORDER = ["intake", "plan", "research", "external", "checkpoint", "compose", "verify"];
const CHECK_ORDER = ["기본값 적용", "검증 실패", "등급 확인", "섹션 제외", "자료 없음", "정보 부족", "서버 오류", "외부 자료 오류"];
const KIND = { "값갈림": "값이 갈림", "대상갈림": "대상이 갈림", "부족": "정보 필요", "신뢰": "자료 신뢰", "외부": "외부 검색" };
const CHECK_HELP = {
  "기본값 적용": "기본값으로 정리한 곳 — 답하면 다시 정리합니다",
  "검증 실패": "근거와 맞지 않아 본문에서 뺀 문장",
  "등급 확인": "넣을지 정해야 하는 자료",
  "섹션 제외": "찾았지만 이번 사건과 맞지 않아 쓰지 않은 자료",
  "자료 없음": "자료에서 확인되지 않은 섹션",
  "정보 부족": "개요에 없어서 채우지 못한 정보",
  "서버 오류": "자료를 받지 못한 곳",
  "외부 자료 오류": "외부 자료를 받지 못한 곳",
};
const TIER = { R3: "공공 공식", R4: "언론", R5: "SNS" };

const id = new URLSearchParams(location.search).get("id") || "";
const sheet = document.getElementById("sheet");
let me = null;
let evById = {};
let pressed = null;
let current = null; // 지금 보이는 덱
const shown = new Set(); // 기본값으로 처리됐지만 다시 열어 둔 질문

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
    el("h1", { class: "doc-title", text: d.heading || d.overview }),
    d.heading && d.heading !== d.overview ? el("p", { class: "doc-overview" }, el("b", { text: "개요" }), d.overview) : null,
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

// 문장 속 핵심 굵게: 서버가 준 위치(prep.emphasis)만 <strong>으로 — 글자는 그대로, textContent로만
function withStrong(text, spans) {
  if (!spans || !spans.length) return text;
  const out = [];
  let at = 0;
  for (const [a, b] of spans) {
    if (a < at || b > text.length || a >= b) continue;
    if (a > at) out.push(text.slice(at, a));
    out.push(el("strong", { class: "key", text: text.slice(a, b) }));
    at = b;
  }
  out.push(text.slice(at));
  return out;
}

function sentence(x, tools = null) {
  const cls = ["item", x.kind === "quote" ? "quote" : "", x.tier === "R2" ? "r2" : ""].join(" ").trim();
  return el("li", { class: cls },
    el("span", { class: "t" }, withStrong(x.text, x.strong)),
    x.marked ? el("span", { class: "tag", text: "AI 판독", title: "스캔 이미지에서 AI가 읽은 글자에 기댄 문장입니다. 원본으로 확인하세요." }) : null,
    x.from ? el("span", { class: "tag from", text: x.from, title: "이 문장이 나온 섹션 (기간 제한을 푼 섹션은 근거 문서 날짜도)" }) : null,
    x.evidence.map(chip), tools);
}

// ───────── 다듬기 (다 만든 덱만): 문장 빼기·되돌리기·순서, 섹션 하나 다시 만들기 ─────────

function canEdit(s) { return current && current.status === "done" && s.editable; }

async function edit(body) {
  try {
    await post(`/api/decks/${encodeURIComponent(id)}/edit`, body);
    load();
  } catch (e) {
    alert(e.message);
  }
}

function move(s, i, step) {
  const ids = s.sentences.map((x) => x.id);
  [ids[i], ids[i + step]] = [ids[i + step], ids[i]];
  edit({ section: s.key, order: ids });
}

function tools(s, x, i, n) {
  if (!canEdit(s)) return null;
  const btn = (text, label, onclick, disabled = false) =>
    el("button", { class: "tool", type: "button", text, title: label, "aria-label": label, disabled, onclick });
  return el("span", { class: "stools no-print" },
    s.qa ? null : btn("↑", "위로 옮기기", () => move(s, i, -1), i === 0),
    s.qa ? null : btn("↓", "아래로 옮기기", () => move(s, i, 1), i === n - 1),
    btn("빼기", "이 문장 빼기", () => edit({ section: s.key, remove: [x.id] })));
}

function sectionTools(s) {
  if (!canEdit(s)) return null;
  const rebuild = el("button", { class: "link", type: "button", text: "이 섹션 다시 만들기",
    onclick: async () => {
      if (!confirm(`'${s.title}'만 다시 찾아 정리합니다. 다른 섹션은 그대로 둡니다. 뺀 문장과 정한 순서는 같은 문장이면 그대로 따라갑니다.`)) return;
      try {
        await post(`/api/decks/${encodeURIComponent(id)}/rebuild`, { section: s.key });
        load();
      } catch (e) { alert(e.message); }
    } });
  return el("p", { class: "sec-tools no-print" },
    s.removed ? el("span", {}, `뺀 문장 ${s.removed}개 · `,
      el("button", { class: "link", type: "button", text: "되돌리기", onclick: () => edit({ section: s.key, restore: true }) }), " · ") : null,
    rebuild);
}

// 예상 질문과 답: 질문(묻는 말이라 근거 없음) 아래 근거 달린 답. 답할 근거가 없으면 그대로 밝힌다
function qaBlock(s) {
  if (s.status === "blocked") return el("p", { class: "none", text: "필요한 정보가 개요에 없어 찾지 않았습니다." });
  if (!s.qa.length) return el("p", { class: "none", text: s.empty_text });
  return el("dl", { class: "qa" }, s.qa.map((g) => [
    el("dt", {}, el("span", { class: "qmark", "aria-hidden": "true", text: "문" }), g.question),
    el("dd", {}, g.answers.length
      ? el("ul", { class: "items" }, g.answers.map((x) => sentence(x, tools(s, x, 0, 1))))
      : el("p", { class: "none", text: "자료에서 확인되지 않음 — 회의 전에 답을 준비하세요" })),
  ]).flat());
}

function decided(d, key) {
  const hs = d.history.filter((h) => h.section === key);
  return hs.length ? hs.map((h) => el("p", { class: "decided" }, el("b", { text: h.by }), ` ${h.text}`)) : null;
}

// 기간 밖 자료(P-31): 최근 N일보다 오래된 보고라 본문에서 뺀 샅샅 문장 — 접어서 참고로만
function staleBlock(s) {
  if (!s.stale || !s.stale.length) return null;
  return el("details", { class: "stale no-print" },
    el("summary", {},
      el("span", { class: "chev", "aria-hidden": "true" }),
      el("b", { text: `기간 밖 자료 ${s.stale.length}건` }),
      el("span", { class: "why", text: `· ${s.recent_days}일 이전 보고` }),
      el("span", { class: "act" })),
    el("ul", { class: "items" }, s.stale.map((c) =>
      el("li", { class: "item" },
        el("span", { class: "t", text: c.text }),
        el("span", { class: "src" }, c.sources.map((x, i) => [
          i ? " · " : "",
          el("a", { href: x.url, target: "_blank", rel: "noopener noreferrer", text: `${x.title || "(제목 없음)"} ${x.page}쪽` }),
          x.date ? ` (${x.date})` : "",
        ]))))));
}

// 참고 그림(P-37): 근거 쪽의 사진·그림 — 내보내기와 같은 그림, 두 장씩 나란히. 누르면 근거 안내
let figNo = 0;
function figureBlock(s) {
  if (!s.figures || !s.figures.length) return null;
  return el("div", { class: "figs" }, s.figures.map((f) => {
    figNo += 1;
    return el("figure", { class: "fig" },
      el("img", { src: `/api/decks/${encodeURIComponent(id)}/figure/${encodeURIComponent(f.id)}`,
        alt: `그림 ${figNo}. ${f.title || "(제목 없음)"} ${f.page}쪽`, loading: "lazy" }),
      el("figcaption", {}, `그림 ${figNo}. ${f.title || "(제목 없음)"} ${f.page}쪽 `, chip(f.id)));
  }));
}

function sectionBlock(no, title, body, extraClass = "", notes = null) {
  return el("section", { class: extraClass },
    el("h2", {}, el("span", { class: "no", text: ROMAN[no] || String(no + 1) + "." }), title), notes, body);
}

function renderDeck(d) {
  evById = Object.fromEntries(d.evidence.map((e) => [e.id, e]));
  figNo = 0;
  let no = 0;
  const parts = [head(d), decided(d, "")];
  if (d.status === "failed") {
    parts.push(el("div", { class: "failed-box" },
      el("p", { text: "자료를 끝까지 만들지 못했습니다. 아래는 멈추기 전까지 모은 내용입니다. 같은 개요로 다시 만들어 보세요." })));
  }
  parts.push(el("p", { class: "legend no-print" },
    el("span", {}, el("button", { class: "ev", type: "button", tabindex: "-1", "aria-hidden": "true", text: "1" }), " 근거 번호 — 누르면 원본 안내"),
    el("span", {}, el("span", { class: "qbar" }), "원문 그대로 인용"),
    el("span", {}, el("span", { class: "tag", text: "AI 판독" }), " 스캔에서 AI가 읽은 글자")));

  parts.push(sectionBlock(no++, "핵심 요약", d.summary.length
    ? el("ul", { class: "items summary" }, d.summary.map((x) => sentence(x)))
    : el("p", { class: "none", text: "요약할 문장이 없습니다. 아래 확인 필요를 보세요." })));

  for (const s of d.sections) {
    let body;
    if (s.kind === "live") {
      body = liveBlock(d.live || {});
    } else if (s.live) { // 공식 목록(외부)을 섹션 안 위에, 내부 근거 문장을 아래에 (P-43)
      const inner = s.sentences.length
        ? el("ul", { class: "items" }, s.sentences.map((x, i) => sentence(x, tools(s, x, i, s.sentences.length))))
        : el("p", { class: "none", text: s.status === "blocked" ? "필요한 정보가 개요에 없어 찾지 않았습니다." : s.empty_text });
      body = [
        el("h3", { class: "sub-h", text: s.external_title }),
        liveBlock(s.live, { intro: "외부 공개 자료입니다. 이 PC에 받아 둔 공개 목록에서 고른 것이라 밖으로 보낸 낱말이 없고, 받은 그대로 보여 줍니다(문장으로 고치지 않음).", empty: "맞는 자료가 없습니다." }),
        el("h3", { class: "sub-h", text: s.internal_title }),
        inner,
      ];
    } else if (s.qa) {
      body = qaBlock(s);
    } else if (s.sentences.length) {
      body = el("ul", { class: "items" }, s.sentences.map((x, i) => sentence(x, tools(s, x, i, s.sentences.length))));
    } else {
      body = el("p", { class: "none", text: s.status === "blocked" ? "필요한 정보가 개요에 없어 찾지 않았습니다." : s.empty_text });
    }
    const lifted = s.period_lifted
      ? el("p", { class: "period-note", text: "개요에서 과거 사례를 찾으셔서 기간 제한 없이 모았습니다. 지난 사건 보고가 섞여 있을 수 있으니 근거의 날짜를 확인하세요." })
      : null;
    parts.push(sectionBlock(no++, s.title, [lifted, body, figureBlock(s), staleBlock(s)], "", [decided(d, s.key), sectionTools(s)]));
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
            c.evidence.map(chip),
            k === "기본값 적용" ? againButton(d, c) : null))),
      ]))));
  }

  parts.push(sectionBlock(no++, "출처", d.evidence.length
    ? el("ol", { class: "sources" }, d.evidence.map((e) =>
      el("li", { id: `src-${e.id}` },
        el("span", { class: "n", text: String(e.n) }),
        el("span", {}, el("a", { href: e.url, target: "_blank", rel: "noopener noreferrer", text: e.title || "(제목 없음)" }),
          el("span", { class: "src", text: ` ${e.page}쪽 · ${SERVER[e.server] || e.server}${e.doc_date ? ` · ${e.doc_date}` : ""}${e.ai_read ? " · AI 판독" : ""}` })))))
    : el("p", { class: "none", text: "본문에 쓴 근거가 없습니다." })));

  sheet.replaceChildren(...parts.flat().filter(Boolean)); // decided()는 문단 배열을 돌려준다
  renderAsks(d);
  document.getElementById("tools-panel").hidden = false;
  document.title = `PREP — ${d.template_title}`;
}

// ───────── 실시간(외부) 구획 ─────────
// 외부 자료는 받은 그대로 보여 준다(고치지 않음). 출처가 준 <b> 강조만 굵게 그리고 글자 참조를 풀어 쓴다.

const ENT = { "&quot;": '"', "&amp;": "&", "&lt;": "<", "&gt;": ">", "&#39;": "'", "&apos;": "'" };
function asGiven(text) {
  const out = [];
  let bold = false;
  for (const part of String(text || "").split(/(<\/?b>)/i)) {
    if (/^<b>$/i.test(part)) { bold = true; continue; }
    if (/^<\/b>$/i.test(part)) { bold = false; continue; }
    if (!part) continue;
    const t = part.replace(/&(quot|amp|lt|gt|#39|apos);/g, (m) => ENT[m]);
    out.push(bold ? el("b", { text: t }) : t);
  }
  return out;
}

// 평문 속 http(s) 주소만 링크로 (글은 textContent로만 넣음 — HTML로 해석하지 않음)
function linkify(text) {
  const out = [];
  for (const part of String(text || "").split(/(https?:\/\/[^\s<>"'()]+)/)) {
    if (!part) continue;
    out.push(/^https?:\/\//.test(part)
      ? el("a", { href: part, target: "_blank", rel: "noopener noreferrer", text: part })
      : part);
  }
  return out;
}

const QSTATE = {
  pending: "아직 보내지 않음 — 보낼지 정하면 찾습니다",
  declined: "보내지 않기로 함",
  error: "받지 못함",
};

function liveBlock(live, opts = {}) {
  const rows = [];
  const queries = live.queries || [];
  const local = queries.filter((q) => q.status === "local"); // 주기 수집형: 받아 둔 목록에서 고름
  rows.push(el("p", { class: "live-note", text: opts.intro || ("외부 공개 자료입니다. 내부 자료와 섞어 문장을 만들지 않았고, 받은 그대로 보여 줍니다. 등급·출처·시각을 함께 확인하세요."
    + (local.length ? " '받아 둔 목록'은 이 PC에 미리 받아 둔 공개 목록에서 고른 것이라, 덱을 만들 때 밖으로 보낸 낱말이 없습니다." : "")) }));
  const lastAt = (qs) => qs.map((q) => q.sent_at).filter(Boolean).sort().pop();
  for (const q of local.filter((q) => q.count)) {
    rows.push(el("p", { class: `sent-words by-${q.kind}` },
      el("span", { class: "k", text: "받아 둔 목록에서 고른 낱말" }), el("q", { text: q.text }),
      el("span", { class: "src", text: ` ${q.source} · ${q.count}건${q.sent_at ? ` · 마지막 수집 ${fmtTime(q.sent_at)}` : ""}` })));
  }
  const empty = local.filter((q) => !q.count);
  if (empty.length) { // 맞는 자료가 없던 출처는 한 줄로
    const at = lastAt(empty);
    rows.push(el("p", { class: "sent-words empty" },
      el("span", { class: "k", text: "받아 둔 목록에서 맞는 자료 없음" }),
      empty.map((q, i) => [i ? " · " : "", q.source, el("span", { class: "src", text: `(‘${q.text}’)` })]),
      at ? el("span", { class: "src", text: ` · 마지막 수집 ${fmtTime(at)}` }) : null));
  }
  for (const q of queries) {
    if (q.status === "local") continue;
    const state = q.status === "sent"
      ? (q.purged ? `보관 기간이 지나 결과를 지웠습니다 (보낸 때 ${fmtTime(q.sent_at)})` : `보낸 때 ${fmtTime(q.sent_at)} · ${q.filtered || `${q.count}건`}`)
      : QSTATE[q.status] || q.status;
    rows.push(el("p", { class: `sent-words by-${q.kind}` },
      el("span", { class: "k", text: "외부 검색에 쓴 낱말" }), el("q", { text: q.text }),
      el("span", { class: "src", text: ` ${q.source} · ${state}` })));
  }
  const items = live.items || [];
  if (live.age_note) rows.push(el("p", { class: "age-note", text: live.age_note }));
  if (items.length) {
    rows.push(el("ul", { class: "ext-items" }, items.map((x) =>
      el("li", { class: `by-${x.kind}` },
        x.age ? el("span", { class: `age ${x.recent ? "recent" : "old"}`, text: x.age }) : null,
        el("a", { href: x.url, target: "_blank", rel: "noopener noreferrer" }, asGiven(x.title)),
        x.description ? el("p", { class: "desc" },
          x.kind === "safety_recall" || x.kind === "car_recall" ? linkify(x.description) : asGiven(x.description)) : null,
        el("p", { class: "ext-meta" },
          el("span", { class: `tier ${x.tier}`, text: TIER[x.tier] || x.tier }),
          " ", el("span", { class: "srcname", text: x.source }),
          x.meta && !x.source.includes(x.meta) ? ` · ${x.meta}` : "",
          x.published_at ? ` · 게시 ${fmtTime(x.published_at)}` : "",
          ` · 받음 ${fmtTime(x.fetched_at)}`)))));
  }
  if (live.hidden) {
    rows.push(el("p", { class: "none", text: `${live.hidden}건은 등급 정책상 넣지 않았습니다. 넣으려면 위 '정해 주세요'나 확인 필요에서 답하세요.` }));
  }
  const off = (live.sources || []).filter((s) => !s.connected).map((s) => s.label);
  if (off.length) rows.push(el("p", { class: "src off", text: `연결되지 않은 출처: ${off.join(", ")}` }));
  if (!(live.queries || []).length && !items.length) {
    rows.push(el("p", { class: "none", text: opts.empty || "받은 외부 자료가 없습니다." }));
  }
  return el("div", { class: "live" }, rows);
}

// ───────── 질문 카드 ─────────

function againButton(d, c) {
  const q = d.questions.find((x) => x.status === "defaulted" && x.prompt === c.text);
  if (!q) return null;
  return el("button", { class: "link again no-print", type: "button", text: "답하기",
    onclick: () => { shown.add(q.id); renderAsks(d); document.getElementById("asks").scrollIntoView({ block: "start" }); } });
}

function optionRow(q, o) {
  const picked = (q.answer ?? q.default) === o.key;
  return el("label", { class: "opt" },
    el("input", { type: "radio", name: q.id, value: o.key, checked: picked }),
    el("span", {}, el("span", { class: "lbl", text: o.label }), o.key === q.default ? el("span", { class: "dflt", text: "기본" }) : null),
    o.preview.length ? el("ul", { class: "pv" }, o.preview.slice(0, 3).map((p) =>
      el("li", {},
        el("span", { class: p.n ? "ev" : "ev blank", text: p.n ? String(p.n) : "0", "aria-hidden": p.n ? null : "true" }),
        el("span", {}, p.text ? el("q", { text: p.text }) : null,
          p.title ? ` ${p.title} ${p.page}쪽` : "")))) : null);
}

// 모든 카드에 '모름' — 기본값으로 정리하고 확인 필요에 남긴다 (정보 부족은 기본값 = 그 정보 없이)
const UNKNOWN = "__default__";

function unknownRow(q) {
  const missing = q.kind === "부족";
  const picked = q.status === "defaulted" && shown.has(q.id);
  return el("label", { class: "opt unknown" },
    el("input", { type: "radio", name: q.free_text ? `${q.id}-mode` : q.id, value: UNKNOWN, checked: picked }),
    el("span", {}, el("span", { class: "lbl", text: missing ? "모름 — 그 정보 없이 정리" : "모름 — 기본값으로 정리" }),
      missing ? el("span", { class: "dflt", text: "기본" }) : null));
}

function card(q) {
  const legend = el("legend", {}, el("span", { class: "kind-tag", text: KIND[q.kind] || q.kind }), q.prompt,
    q.section ? el("span", { class: "where", text: q.section }) : null);
  if (q.free_text) {
    const input = el("input", { type: "text", name: q.id, maxlength: "60", value: q.status === "answered" ? q.answer || "" : "", "aria-label": q.prompt });
    const unknown = unknownRow(q);
    input.addEventListener("input", () => { if (input.value.trim()) unknown.querySelector("input").checked = false; });
    unknown.querySelector("input").addEventListener("change", () => { input.value = ""; });
    return el("fieldset", { class: "card" }, legend, el("div", { class: "free" }, input), unknown);
  }
  const options = q.options.filter((o) => o.key);  // 정보 부족의 빈 key('모름')는 아래 공통 줄로
  return el("fieldset", { class: "card" }, legend, options.map((o) => optionRow(q, o)), unknownRow(q));
}

function renderAsks(d) {
  const box = document.getElementById("asks");
  const qs = d.questions.filter((q) => q.status === "open" || shown.has(q.id));
  box.hidden = !qs.length || d.status !== "done";
  if (box.hidden) return;
  const later = d.questions.filter((q) => q.status === "defaulted" && !shown.has(q.id)).length;
  document.getElementById("asks-lead").textContent =
    "자료가 갈리는 곳입니다. 지금 덱은 기본값으로 정리돼 있고, 답하면 해당 부분만 다시 정리합니다." +
    (later ? ` 나머지 ${later}개는 기본값으로 정리해 아래 확인 필요에 모았습니다.` : "");
  document.getElementById("cards").replaceChildren(...qs.map(card));
  document.getElementById("ask-error").textContent = "";
}

document.getElementById("ask-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const answers = {};
  for (const q of current.questions.filter((x) => x.status === "open" || shown.has(x.id))) {
    if (q.free_text) {
      const v = ev.target.querySelector(`input[name="${q.id}"]`).value.trim();
      if (v) answers[q.id] = v;
      else if (ev.target.querySelector(`input[name="${q.id}-mode"]:checked`)) answers[q.id] = UNKNOWN;
    } else {
      const r = ev.target.querySelector(`input[name="${q.id}"]:checked`);
      if (r) answers[q.id] = r.value;
    }
  }
  await sendAnswers({ answers });
});
document.getElementById("ask-default").addEventListener("click", () => sendAnswers({ all_default: true }));

async function sendAnswers(body) {
  const err = document.getElementById("ask-error");
  if (body.answers && !Object.keys(body.answers).length) { err.textContent = "답을 하나 이상 고르거나 적어 주세요."; return; }
  try {
    await post(`/api/decks/${encodeURIComponent(id)}/answers`, body);
    shown.clear();
    document.getElementById("asks").hidden = true;
    load();
  } catch (e) {
    err.textContent = e.message;
  }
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

// 내려받기: 받은 파일을 메모리(blob)에서 바로 저장 — 실패하면 이유를 보여 준다
async function download(fmt, btn) {
  const err = document.getElementById("dl-error");
  err.textContent = "";
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = "만드는 중…";
  try {
    const res = await fetch(`/api/decks/${encodeURIComponent(id)}/export/${fmt}`, { credentials: "same-origin" });
    if (res.status === 401) { location.href = "/login"; return; }
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(typeof body.detail === "string" ? body.detail : "내려받지 못했습니다.");
    }
    const disp = res.headers.get("Content-Disposition") || "";
    const utf = disp.match(/filename\*=UTF-8''([^;]+)/); // 한글 파일 이름 (내용 요약)
    const plain = disp.match(/filename="([^"]+)"/);
    const name = utf ? decodeURIComponent(utf[1]) : plain ? plain[1] : `PREP.${fmt}`;
    const url = URL.createObjectURL(await res.blob());
    const a = el("a", { href: url, download: name });
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  } catch (e) {
    err.textContent = e.message;
  } finally {
    btn.disabled = false;
    btn.textContent = label;
  }
}
for (const fmt of ["hwpx", "pdf"]) {
  const btn = document.getElementById(`dl-${fmt}`);
  btn.addEventListener("click", () => download(fmt, btn));
}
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
  current = d;
  if (d.status === "running") {
    document.getElementById("asks").hidden = true;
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
