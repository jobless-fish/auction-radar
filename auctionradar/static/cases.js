// 활용 사례 창: 로고 옆 ? 를 누르면 뜬다. 모든 화면이 함께 쓴다.
// made는 이 저장소에 실제로 만든 화면(그림은 그 화면을 찍은 것), 나머지는 구상 화면(숫자는 예시, 원본은 docs/cases/mock.html).
(() => {
  "use strict";
  const { el, scrollUi } = window.AR;
  const HERE = new URL(".", document.currentScript.src); // 관리자 화면은 한 단계 아래에 있다
  const CASES = [
    { tab: "발주", who: "외식 체인", made: "매장과 재고는 가상, 가격은 실제 경매가입니다.", img: "case-order.webp",
      title: "매장마다 내일 살 양을 알려 주는 발주 프로그램",
      alt: "매장별 발주 제안 화면. 품목마다 지금 재고, 내일 쓸 양, 제안 수량과 금액이 있다",
      pain: "감으로 주문하면 비싼 날 많이 사거나, 남아서 버립니다.",
      how: ["예상 판매와 남은 재고, 오늘 경매가로 매장마다 살 양을 계산합니다.", "점장이 까닭을 보고 승인하거나 고칩니다. 누가 왜 바꿨는지 기록이 남습니다."],
      next: "판매(POS)와 재고 프로그램을 연결하면 실제 매장에서 쓸 수 있습니다." },
    { tab: "기업 구매", who: "급식·식품 제조", img: "case-biz.webp",
      title: "거래처 단가가 시세와 벌어지면 먼저 알려 주기",
      alt: "품목별 계약 단가와 경매가를 비교하고 재협상할 품목을 표시한 구상 화면",
      pain: "계약 단가는 그대로인데 시장 값은 매일 바뀌어, 비싸게 사고 있어도 늦게 압니다.",
      how: ["계약 단가와 경매가를 날마다 비교해 다시 협의할 품목을 고릅니다.", "거래처에 보낼 글과 근거 자료를 초안으로 만들고, 담당자가 확인해 보냅니다."],
      next: "같은 방식으로 원자재, 포장재, 물류비 계약도 볼 수 있습니다." },
    { tab: "그로스", who: "장보기 앱·쇼핑몰", img: "case-growth.webp",
      title: "값이 내린 품목으로 오늘의 혜택 만들기",
      alt: "값이 내린 품목 후보, 고객이 보는 앱 화면, 문구 실험 결과를 나란히 둔 구상 화면",
      pain: "할인 품목을 사람이 고르면 때를 놓치고, 무엇이 효과 있었는지 남지 않습니다.",
      how: ["경매가가 크게 내린 품목을 골라 최근에 산 고객과 묶습니다.", "알림 문구를 두 가지로 나눠 보내고, 누른 비율과 구매 비율로 비교합니다."],
      next: "반응이 좋았던 품목과 문구를 배워 다음 혜택을 추천합니다." },
    { tab: "마트", who: "동네 마트·유통 상품팀", img: "case-md.webp",
      title: "원가가 바뀐 만큼 판매가와 행사 고치기",
      alt: "품목별 지금 판매가와 제안 판매가, 마진율, 다음 주 행사 달력이 있는 구상 화면",
      pain: "원가가 올라도 판매가를 늦게 바꾸면 팔수록 손해가 납니다.",
      how: ["목표 마진율에 맞춘 판매가를 품목마다 제안합니다.", "값이 내린 품목은 다음 주 행사 후보로 올립니다."],
      next: "판매량 변화까지 배우면 가장 많이 남는 가격을 찾을 수 있습니다." },
    { tab: "AI 보고", who: "경영진·팀", made: "Claude가 실제로 쓴 해설입니다.", img: "case-report.webp",
      title: "숫자가 맞는지 확인하고 올리는 AI 보고서",
      alt: "오늘의 해설 화면. 문장마다 근거 번호가 붙어 있다",
      pain: "매일 자료를 모아 보고서를 쓰는 데 시간이 들고, AI에 맡기면 틀린 숫자가 걱정됩니다.",
      how: ["모은 숫자만 AI에 보내 오늘 상황을 글로 받습니다.", "문장마다 근거를 붙이고, 근거와 숫자가 다르면 코드가 그 문장을 뺍니다."],
      next: "매출, 재고, 광고 성과처럼 다른 숫자로 바꿔도 같은 방식으로 됩니다." },
    { tab: "산지·출하", who: "농가·산지 유통", made: "실제 경매 자료입니다.", img: "case-ship.webp",
      title: "오늘 값을 더 쳐주는 시장 찾기",
      alt: "상추의 시장별 오늘 평균 가격과 물량 비중 표",
      pain: "늘 보내던 시장에만 보내면 다른 시장이 더 비싼 날을 모르고 지나갑니다.",
      how: ["전국 공영도매시장의 오늘 평균을 품목마다 나란히 보여 줍니다.", "물량이 많은 시장부터 보여 주고, 낙찰 건수를 함께 적습니다."],
      next: "등급과 운송비를 넣으면 보낼 시장을 추천할 수 있습니다." },
  ];
  let dlg = null;
  let at = 0;
  const ui = {};
  function button(cls, label, text, onClick) {
    const b = el("button", cls, text);
    b.type = "button";
    if (label) b.setAttribute("aria-label", label);
    b.addEventListener("click", onClick);
    return b;
  }
  function build() {
    dlg = el("dialog", "cases");
    dlg.setAttribute("aria-labelledby", "cases-h");
    const head = el("header");
    const h = el("h2", "", "어디에 쓸 수 있나");
    h.id = "cases-h";
    ui.count = el("span", "c-count");
    head.append(h, ui.count, button("c-close", "닫기", "×", () => dlg.close()));
    ui.tabs = el("div", "c-tabs");
    ui.tabs.setAttribute("role", "group");
    ui.tabs.setAttribute("aria-label", "사례 고르기");
    ui.tabs.append(...CASES.map((c, i) => button("", "", c.tab, () => go(i))));
    const main = el("div", "c-main");
    const pic = el("figure", "c-pic");
    ui.img = el("img");
    ui.img.width = 1600;
    ui.img.height = 1000;
    pic.append(ui.img, button("c-go prev", "앞 사례", "‹", () => go(at - 1)), button("c-go next", "다음 사례", "›", () => go(at + 1)));
    const side = el("div", "c-side");
    ui.text = el("div", "c-text scroll");
    ui.text.setAttribute("aria-live", "polite");
    side.append(ui.text);
    main.append(pic, side);
    dlg.append(head, ui.tabs, main);
    dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); }); // 창 바깥을 누르면 닫는다
    dlg.addEventListener("keydown", (e) => {
      if (e.key === "ArrowLeft") go(at - 1);
      else if (e.key === "ArrowRight") go(at + 1);
    });
    document.body.append(dlg);
    scrollUi(ui.text);
  }
  function preload(i) { // 누르자마자 보이게 앞뒤 그림을 미리 받는다
    new Image().src = new URL(CASES[(i + CASES.length) % CASES.length].img, HERE).href;
  }
  function go(i) {
    at = (i + CASES.length) % CASES.length;
    const c = CASES[at];
    ui.count.textContent = `${at + 1} / ${CASES.length}`;
    [...ui.tabs.children].forEach((b, k) => b.setAttribute("aria-pressed", k === at ? "true" : "false"));
    const on = ui.tabs.children[at];
    ui.tabs.scrollLeft = on.offsetLeft - (ui.tabs.clientWidth - on.offsetWidth) / 2;
    ui.img.src = new URL(c.img, HERE).href;
    ui.img.alt = c.alt;
    const top = el("p", "c-who");
    top.append(el("span", `mark ${c.made ? "real" : "fake"}`, c.made ? "만든 화면" : "구상 화면"), document.createTextNode(c.who));
    const how = el("ul");
    how.append(...c.how.map((t) => el("li", "", t)));
    ui.text.replaceChildren(top, el("h3", "", c.title), el("h4", "", "어려운 점"), el("p", "", c.pain), el("h4", "", "이렇게 돕습니다"), how,
      el("h4", "", "더 넓히면"), el("p", "", c.next), el("p", "c-note", c.made || "그림 속 회사와 숫자는 모두 예시입니다."));
    ui.text.scrollTop = 0;
    preload(at + 1);
    preload(at - 1);
  }
  window.addEventListener("load", () => setTimeout(preload, 1500, 0));
  document.getElementById("cases-open").addEventListener("click", () => {
    if (!dlg) build();
    dlg.showModal();
    go(at);
  });
})();
