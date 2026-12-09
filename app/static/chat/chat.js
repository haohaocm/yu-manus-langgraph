/**
 * FE-DSH-UI：DSH 风格对话壳。
 * 用户右气泡 / AI 左栏；过程写入思考块，完成后 collapseThink。
 * API：/agent/stream、/agent/hitl/resume、/agent/cancel；会话 localStorage。
 */
(function () {
  "use strict";

  const SESS_KEY = "yu_manus_chat_sessions_v1";
  const CUR_KEY = "yu_manus_chat_current_thread";
  const THINK_LINE_MAX = 220;
  const THINK_LINES_CAP = 80;

  const el = {
    timeline: document.getElementById("timeline"),
    empty: document.getElementById("emptyState"),
    input: document.getElementById("input"),
    btnSend: document.getElementById("btnSend"),
    btnStop: document.getElementById("btnStop"),
    btnNew: document.getElementById("btnNew"),
    sessionList: document.getElementById("sessionList"),
    runStatus: document.getElementById("runStatus"),
    tidLabel: document.getElementById("tidLabel"),
    maxSteps: document.getElementById("maxSteps"),
    devToggle: document.getElementById("devToggle"),
    devDrawer: document.getElementById("devDrawer"),
    devFeed: document.getElementById("devFeed"),
  };

  let es = null;
  let currentRunId = "";
  let currentThread = localStorage.getItem(CUR_KEY) || "";
  /** @type {{ wrap: HTMLElement, think: HTMLDetailsElement, body: HTMLElement, answer: HTMLElement, steps: number } | null} */
  let turn = null;
  let running = false;

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function nowClock() {
    const d = new Date();
    return (
      String(d.getHours()).padStart(2, "0") +
      ":" +
      String(d.getMinutes()).padStart(2, "0")
    );
  }

  function loadSessions() {
    try {
      return JSON.parse(localStorage.getItem(SESS_KEY) || "[]");
    } catch {
      return [];
    }
  }

  function saveSessions(list) {
    localStorage.setItem(SESS_KEY, JSON.stringify(list.slice(0, 40)));
  }

  function upsertSession(tid, preview) {
    if (!tid) return;
    const list = loadSessions().filter((s) => s.id !== tid);
    list.unshift({
      id: tid,
      preview: (preview || "").slice(0, 80),
      updatedAt: Date.now(),
    });
    saveSessions(list);
    renderSessions();
  }

  function renderSessions() {
    const list = loadSessions();
    el.sessionList.innerHTML = "";
    if (!list.length) {
      el.sessionList.innerHTML =
        '<div class="sess-empty">暂无会话</div>';
      return;
    }
    list.forEach((s) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "session-item" + (s.id === currentThread ? " active" : "");
      b.innerHTML =
        "<span>" +
        esc((s.preview || s.id).slice(0, 36) || "会话") +
        '</span><span class="meta">' +
        esc(s.id) +
        "</span>";
      b.onclick = () => switchThread(s.id);
      el.sessionList.appendChild(b);
    });
  }

  function setStatus(kind, text) {
    el.runStatus.className = "status-pill " + kind;
    el.runStatus.textContent = text;
  }

  function setThread(tid) {
    currentThread = tid || "";
    if (currentThread) localStorage.setItem(CUR_KEY, currentThread);
    else localStorage.removeItem(CUR_KEY);
    el.tidLabel.textContent = currentThread || "—";
    renderSessions();
  }

  function hideEmpty() {
    if (el.empty) el.empty.hidden = true;
  }

  function scrollBottom() {
    el.timeline.scrollTop = el.timeline.scrollHeight;
  }

  function appendUser(text) {
    hideEmpty();
    const wrap = document.createElement("div");
    wrap.className = "msg user";
    wrap.innerHTML =
      '<div class="bubble">' +
      esc(text) +
      '</div><div class="msg-meta"><span class="time">' +
      esc(nowClock()) +
      "</span></div>";
    el.timeline.appendChild(wrap);
    scrollBottom();
  }

  /**
   * 确保本轮助手 turn 存在：思考块 + 答复区。
   * @returns {NonNullable<typeof turn>}
   */
  function ensureTurn() {
    if (turn) return turn;
    hideEmpty();
    const wrap = document.createElement("div");
    wrap.className = "msg assistant-turn";
    wrap.innerHTML =
      '<details class="think" open>' +
      '<summary class="think-summary">思考中…</summary>' +
      '<div class="think-body"></div>' +
      "</details>" +
      '<div class="answer streaming"></div>';
    el.timeline.appendChild(wrap);
    turn = {
      wrap: wrap,
      think: wrap.querySelector(".think"),
      body: wrap.querySelector(".think-body"),
      answer: wrap.querySelector(".answer"),
      steps: 0,
    };
    return turn;
  }

  /**
   * 向思考块追加一行小字过程（截断防刷屏）。
   * @param {string} label
   * @param {string} [detail]
   */
  function appendThinkLine(label, detail) {
    const t = ensureTurn();
    if (t.steps >= THINK_LINES_CAP) return;
    t.steps += 1;
    const line = document.createElement("div");
    line.className = "think-line";
    let text = "› " + label;
    if (detail) {
      const d = String(detail).replace(/\s+/g, " ").trim();
      if (d) text += " · " + d.slice(0, THINK_LINE_MAX);
    }
    line.textContent = text;
    t.body.appendChild(line);
    const sum = t.think.querySelector(".think-summary");
    if (sum) sum.textContent = "思考中 · " + t.steps + " 步…";
    t.think.open = true;
    scrollBottom();
  }

  /**
   * 完整回答后折叠思考过程；summary 改为「已思考 · N 步」。
   */
  function collapseThink() {
    if (!turn) return;
    const t = turn;
    const sum = t.think.querySelector(".think-summary");
    if (sum) {
      sum.textContent =
        t.steps > 0 ? "已思考 · " + t.steps + " 步" : "思考过程";
    }
    t.think.open = false;
  }

  function finishTurn() {
    if (!turn) return;
    turn.answer.classList.remove("streaming");
    if (!turn.answer.textContent.trim() && turn.steps === 0) {
      turn.answer.textContent = "（无文本答复）";
    }
    collapseThink();
    turn = null;
  }

  function appendAnswerDelta(delta) {
    const t = ensureTurn();
    t.answer.textContent += delta || "";
    scrollBottom();
  }

  function setAnswerText(text) {
    const t = ensureTurn();
    t.answer.textContent = text || "";
    scrollBottom();
  }

  function appendHitl(data) {
    hideEmpty();
    const host = turn ? turn.wrap : el.timeline;
    const d = document.createElement("div");
    d.className = "card hitl";
    const tool = data.tool || (data.proposal && data.proposal.tool) || "tool";
    const pathCmd =
      data.path ||
      data.command ||
      (data.proposal && (data.proposal.path || data.proposal.command)) ||
      "";
    const preview =
      data.diff_text ||
      data.preview_text ||
      (data.proposal &&
        (data.proposal.diff_text || data.proposal.preview_text)) ||
      "";
    const mcp =
      data.mcp_target ||
      (data.proposal && data.proposal.mcp_target) ||
      "";
    const risk =
      data.risk ||
      (data.proposal && data.proposal.verdict && data.proposal.verdict.risk) ||
      "";
    d.innerHTML =
      '<div class="hitl-title">待确认 · ' +
      esc(tool) +
      "</div>" +
      '<div class="hitl-body">' +
      "path/cmd: " +
      esc(pathCmd) +
      "\n" +
      (mcp ? "mcp: " + esc(mcp) + "\n" : "") +
      (risk ? "risk: " + esc(risk) + "\n" : "") +
      "\n" +
      esc(String(preview).slice(0, 4000)) +
      "</div>" +
      '<div class="hitl-actions">' +
      '<input class="note" placeholder="备注（可选）" />' +
      '<button type="button" class="btn primary hitl-ok">批准</button>' +
      '<button type="button" class="btn secondary hitl-no">拒绝</button>' +
      "</div>";
    const note = d.querySelector(".note");
    d.querySelector(".hitl-ok").onclick = () => {
      resumeHitl("approve", note.value || "");
      d.querySelector(".hitl-actions").innerHTML =
        '<span class="hitl-ok-msg">已批准，继续运行…</span>';
    };
    d.querySelector(".hitl-no").onclick = () => {
      resumeHitl("reject", note.value || "");
      d.querySelector(".hitl-actions").innerHTML =
        '<span class="hitl-no-msg">已拒绝</span>';
    };
    if (turn) {
      collapseThink();
      host.appendChild(d);
    } else {
      el.timeline.appendChild(d);
    }
    scrollBottom();
  }

  function closeEs() {
    if (es) {
      try {
        es.close();
      } catch (_) {}
      es = null;
    }
  }

  function setRunning(on) {
    running = on;
    el.btnSend.disabled = on;
    el.btnStop.disabled = !on;
    el.input.disabled = on;
  }

  function devLog(obj) {
    if (!el.devToggle.checked) return;
    el.devFeed.textContent +=
      (typeof obj === "string" ? obj : JSON.stringify(obj)) + "\n";
  }

  function nodeLabel(name) {
    if (name === "query_rewrite") return "提问整理";
    if (name === "plan_clf") return "是否规划";
    if (name === "plan") return "制定计划";
    if (name === "tools") return "调用工具";
    if (name === "reason") return "推理";
    if (name === "summarize") return "汇总答复";
    return name || "步骤";
  }

  function onEvent(data) {
    devLog(data);
    const t = data.type;
    if (data.thread_id) setThread(data.thread_id);
    if (data.run_id) currentRunId = data.run_id;

    if (t === "start") {
      setStatus("running", "运行中");
      appendThinkLine("开始运行", data.run_id ? "run " + data.run_id.slice(0, 8) : "");
      return;
    }
    if (t === "token" && (data.node === "summarize" || !data.node || data.delta)) {
      appendAnswerDelta(data.delta || "");
      return;
    }
    if (t === "node") {
      const name = data.node || "node";
      let detail = "";
      if (data.summary) detail = data.summary;
      else if (data.step_logs_tail) {
        detail = [].concat(data.step_logs_tail).join(" ").slice(0, THINK_LINE_MAX);
      }
      appendThinkLine(nodeLabel(name), detail);
      return;
    }
    if (t === "hitl_required") {
      setStatus("hitl", "等待审批");
      appendThinkLine("等待人工确认", data.tool || "");
      setRunning(false);
      closeEs();
      appendHitl(data);
      return;
    }
    if (t === "done") {
      setStatus("done", "完成");
      if (data.answer || data.final_answer) {
        const ans = data.answer || data.final_answer || "";
        const cur = turn && turn.answer.textContent.trim();
        if (!cur) setAnswerText(ans);
        else if (ans && !cur.includes(ans.slice(0, Math.min(40, ans.length)))) {
          setAnswerText(ans);
        }
      }
      finishTurn();
      setRunning(false);
      closeEs();
      upsertSession(currentThread, data.answer || data.end_reason || "完成");
      return;
    }
    if (t === "cancelled") {
      setStatus("cancelled", "已取消");
      appendThinkLine("已取消", "");
      finishTurn();
      setRunning(false);
      closeEs();
      return;
    }
    if (t === "error") {
      setStatus("error", "错误");
      appendThinkLine("错误", data.error || data.message || "");
      const msg = data.error || data.message || JSON.stringify(data);
      if (turn) {
        turn.answer.textContent =
          (turn.answer.textContent ? turn.answer.textContent + "\n\n" : "") +
          "错误：" +
          msg;
      } else {
        ensureTurn();
        turn.answer.textContent = "错误：" + msg;
      }
      finishTurn();
      setRunning(false);
      closeEs();
      return;
    }
    if (t === "hitl_resumed") {
      setStatus("running", "审批后续跑");
      setRunning(true);
      // 续跑新开一轮思考（旧 turn 已在 HITL 时折叠）
      turn = null;
      appendThinkLine("审批后续跑", data.decision || "");
    }
  }

  function startStream(url) {
    closeEs();
    setRunning(true);
    turn = null;
    el.devFeed.textContent = "";
    es = new EventSource(url);
    es.onmessage = (ev) => {
      let data;
      try {
        data = JSON.parse(ev.data);
      } catch {
        devLog(ev.data);
        return;
      }
      onEvent(data);
    };
    es.onerror = () => {
      if (!running) return;
      setStatus("error", "连接中断");
      appendThinkLine("SSE 中断", "事件流异常结束");
      if (turn) {
        turn.answer.textContent =
          turn.answer.textContent ||
          "连接中断（模型或隧道可能不可用）";
      }
      finishTurn();
      setRunning(false);
      closeEs();
    };
  }

  function sendMessage(raw) {
    const text = (raw == null ? el.input.value : raw).trim();
    if (!text || running) return;
    el.input.value = "";
    appendUser(text);
    upsertSession(currentThread || "(pending)", text);
    const q = new URLSearchParams();
    q.set("message", text);
    q.set("max_steps", String(el.maxSteps.value || 12));
    if (currentThread) q.set("thread_id", currentThread);
    setStatus("running", "运行中");
    startStream("/agent/stream?" + q.toString());
  }

  function resumeHitl(decision, note) {
    if (!currentThread) {
      appendThinkLine("无法续跑", "缺少 thread_id");
      return;
    }
    const q = new URLSearchParams();
    q.set("thread_id", currentThread);
    q.set("decision", decision);
    if (note) q.set("note", note);
    setStatus("running", "续跑中");
    startStream("/agent/hitl/resume?" + q.toString());
  }

  async function stopRun() {
    closeEs();
    const q = new URLSearchParams();
    if (currentRunId) q.set("run_id", currentRunId);
    if (currentThread) q.set("thread_id", currentThread);
    try {
      await fetch("/agent/cancel?" + q.toString(), { method: "GET" });
      setStatus("cancelled", "已取消");
      appendThinkLine("已请求取消", "cancel 已发送");
    } catch (e) {
      setStatus("error", "取消失败");
      appendThinkLine("取消失败", String(e));
    }
    finishTurn();
    setRunning(false);
  }

  function emptyHtml() {
    return (
      "<h1>YuManus</h1>" +
      "<p>用自然语言让 Agent 读写工作区、跑测、调用 MCP。Enter 发送，Shift+Enter 换行。</p>" +
      '<div class="examples">' +
      '<button type="button" class="ex" data-msg="请用 list_dir 看工作区根目录，然后 terminate，outcome=success。">摸一下目录</button>' +
      '<button type="button" class="ex" data-msg="写 outputs/hello.txt 内容为 hello，然后 terminate 成功结束。">写个小文件</button>' +
      '<button type="button" class="ex" data-msg="请调用 MCP echo，arguments_json 为 {&quot;text&quot;:&quot;hi&quot;}，再 terminate。">试一下 MCP</button>' +
      "</div>"
    );
  }

  function newChat() {
    closeEs();
    setRunning(false);
    turn = null;
    setThread("");
    currentRunId = "";
    el.timeline.innerHTML = "";
    const empty = document.createElement("div");
    empty.id = "emptyState";
    empty.className = "empty";
    empty.innerHTML = emptyHtml();
    el.timeline.appendChild(empty);
    el.empty = empty;
    bindExamples();
    setStatus("idle", "空闲");
  }

  function switchThread(tid) {
    if (running) return;
    setThread(tid);
    el.timeline.innerHTML =
      '<div class="empty"><p>已切换到会话 <code>' +
      esc(tid) +
      "</code>。继续输入将续聊该 thread。</p></div>";
    el.empty = el.timeline.querySelector(".empty");
    setStatus("idle", "续聊就绪");
  }

  function bindExamples() {
    document.querySelectorAll(".ex").forEach((btn) => {
      btn.onclick = () => sendMessage(btn.getAttribute("data-msg") || "");
    });
  }

  el.btnSend.onclick = () => sendMessage();
  el.btnStop.onclick = () => stopRun();
  el.btnNew.onclick = () => newChat();
  el.devToggle.onchange = () => {
    el.devDrawer.hidden = !el.devToggle.checked;
  };
  el.input.addEventListener("keydown", (ev) => {
    if (ev.key !== "Enter") return;
    if (ev.shiftKey) return;
    ev.preventDefault();
    sendMessage();
  });

  bindExamples();
  setThread(currentThread);
  renderSessions();
  if (currentThread) {
    setStatus("idle", "续聊就绪");
    el.tidLabel.textContent = currentThread;
  }
})();
