/**
 * FE-CHAT-B：DSH 对话壳 + 工作区文件树 / Monaco / 命令输出。
 * API：/agent/stream、hitl/resume、cancel；/workspace/tree|file|shell。
 */
(function () {
  "use strict";

  const SESS_KEY = "yu_manus_chat_sessions_v1";
  const CUR_KEY = "yu_manus_chat_current_thread";
  const IDE_KEY = "yu_manus_ide_open";
  /** 仅 UI 用：发消息时尚无 UUID；禁止写入 localStorage / 禁止当 thread_id 续聊 */
  const THREAD_PLACEHOLDER = "(pending)";
  const THINK_LINE_MAX = 220;
  const THINK_LINES_CAP = 80;
  const INPUT_PLACEHOLDER_IDLE = "发消息或创建任务…";
  const INPUT_PLACEHOLDER_RUNNING = "任务执行中，可先输入，结束后发送";

  /** 文件树图标：按扩展名归类，类名 ico-<类型> 决定颜色。 */
  const FILE_ICON_TYPES = {
    py: "py",
    js: "js", mjs: "js", cjs: "js", jsx: "js",
    ts: "ts", tsx: "ts",
    md: "md", markdown: "md",
    json: "json", jsonl: "json",
    html: "web", htm: "web", css: "web",
    txt: "text", log: "text", csv: "text",
    png: "img", jpg: "img", jpeg: "img", gif: "img", svg: "img", webp: "img", ico: "img",
  };
  const SVG_FOLDER =
    '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M1.5 3h4.2l1.6 1.6h7.2v8.9h-13z" fill="currentColor"/></svg>';
  const SVG_FILE =
    '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3.5 1.5h6l3 3v10h-9z" fill="none" stroke="currentColor" stroke-width="1.3"/>' +
    '<path d="M9.5 1.5v3h3" fill="none" stroke="currentColor" stroke-width="1.3"/>' +
    '<path d="M5.5 8.5h5M5.5 11h5" stroke="currentColor" stroke-width="1.1"/></svg>';
  const SVG_IMAGE =
    '<svg viewBox="0 0 16 16" aria-hidden="true"><rect x="1.5" y="2.5" width="13" height="11" rx="1.5" fill="none" stroke="currentColor" stroke-width="1.3"/>' +
    '<circle cx="5.5" cy="6" r="1.3" fill="currentColor"/><path d="M2.5 12.5l4-4 3 3 2-2 2.5 3" fill="none" stroke="currentColor" stroke-width="1.2"/></svg>';
  const SVG_UP =
    '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 13V3M3.5 7.5L8 3l4.5 4.5" fill="none" stroke="currentColor" stroke-width="1.5"/></svg>';

  const el = {
    app: document.getElementById("app"),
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
    fileTree: document.getElementById("fileTree"),
    editorPath: document.getElementById("editorPath"),
    monacoHost: document.getElementById("monacoHost"),
    editorFallback: document.getElementById("editorFallback"),
    btnTreeRefresh: document.getElementById("btnTreeRefresh"),
    btnSaveFile: document.getElementById("btnSaveFile"),
    btnToggleIde: document.getElementById("btnToggleIde"),
    termPanel: document.getElementById("termPanel"),
    termFeed: document.getElementById("termFeed"),
    btnTermToggle: document.getElementById("btnTermToggle"),
    btnTermClear: document.getElementById("btnTermClear"),
    termCwd: document.getElementById("termCwd"),
    termCmd: document.getElementById("termCmd"),
    btnTermRun: document.getElementById("btnTermRun"),
  };

  let es = null;
  let currentRunId = "";
  /** 是否为可续聊的真实 thread_id（排除空串与占位符）。 */
  function isRealThreadId(tid) {
    const s = String(tid == null ? "" : tid).trim();
    if (!s) return false;
    const low = s.toLowerCase();
    if (low === THREAD_PLACEHOLDER || low === "pending") return false;
    return true;
  }

  let currentThread = localStorage.getItem(CUR_KEY) || "";
  if (!isRealThreadId(currentThread)) currentThread = "";
  /** @type {{ wrap: HTMLElement, think: HTMLDetailsElement, body: HTMLElement, answer: HTMLElement, steps: number } | null} */
  let turn = null;
  let running = false;
  let treePath = ".";
  let openFilePath = "";
  let monacoEditor = null;
  let monacoReady = false;
  let useFallbackEditor = false;

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function nowClock() {
    const d = new Date();
    return String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0");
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
    // 禁止把占位符写进会话列表，否则会被当成可续聊 thread
    if (!isRealThreadId(tid)) return;
    const list = loadSessions()
      .filter((s) => isRealThreadId(s.id) && s.id !== tid);
    list.unshift({ id: tid, preview: (preview || "").slice(0, 80), updatedAt: Date.now() });
    saveSessions(list);
    renderSessions();
  }

  /** 清理历史污染：去掉 localStorage 里的 (pending) 伪会话。 */
  function scrubInvalidSessions() {
    const cleaned = loadSessions().filter((s) => isRealThreadId(s && s.id));
    saveSessions(cleaned);
    if (!isRealThreadId(currentThread)) {
      currentThread = "";
      localStorage.removeItem(CUR_KEY);
    }
  }

  function renderSessions() {
    const list = loadSessions().filter((s) => isRealThreadId(s.id));
    el.sessionList.innerHTML = "";
    if (!list.length) {
      el.sessionList.innerHTML = '<div class="sess-empty">暂无会话</div>';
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

  /** 更新顶部运行状态胶囊，并可选写入悬停说明（如 verification_reason）。 */
  function setStatus(kind, text, title) {
    el.runStatus.className = "status-pill " + kind;
    el.runStatus.textContent = text;
    el.runStatus.title = title || "";
  }

  /** 将终态 status 与统一验证字段 verification 映射为前端胶囊样式与中文文案。 */
  function formatDoneStatus(data) {
    const st = String((data && data.status) || "completed");
    const ver = String((data && data.verification) || "");
    const reason = String(
      (data && (data.verification_reason || data.end_reason)) || ""
    );
    if (st === "cancelled" || (data && data.cancelled)) {
      return { kind: "cancelled", label: "已取消 · 未验证", detail: reason };
    }
    if (st === "budget_exceeded") {
      return { kind: "warn", label: "已达上限 · 未验证", detail: reason };
    }
    if (st === "abandoned" || st === "error") {
      return { kind: "error", label: "未完成 · 验证失败", detail: reason };
    }
    if (ver === "verified") {
      return { kind: "done", label: "已完成 · 已验证", detail: reason };
    }
    if (ver === "failed") {
      return { kind: "error", label: "已完成 · 验证失败", detail: reason };
    }
    if (ver === "unverified") {
      return { kind: "warn", label: "已完成 · 未验证", detail: reason };
    }
    if (ver === "not_required") {
      return { kind: "done", label: "已完成 · 无需验证", detail: reason };
    }
    return { kind: "done", label: "完成", detail: reason };
  }

  function setThread(tid) {
    currentThread = isRealThreadId(tid) ? String(tid).trim() : "";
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

  function termLog(line) {
    el.termFeed.textContent += line + "\n";
    el.termFeed.scrollTop = el.termFeed.scrollHeight;
    el.termPanel.classList.remove("collapsed");
  }

  /**
   * 人点受控 shell：POST /workspace/shell，结果写入命令输出面板（不经 Agent）。
   */
  async function runWorkspaceShell() {
    const command = (el.termCmd.value || "").trim();
    const working_directory = (el.termCwd.value || ".").trim() || ".";
    if (!command) {
      termLog("[shell] empty command");
      return;
    }
    el.btnTermRun.disabled = true;
    termLog("$ (" + working_directory + ") " + command);
    try {
      const r = await fetch("/workspace/shell", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ command: command, working_directory: working_directory }),
      });
      let data = {};
      try {
        data = await r.json();
      } catch (_) {
        data = {};
      }
      if (!r.ok) {
        const detail = data.detail || data.error || r.statusText || String(r.status);
        termLog("[shell] fail " + r.status + ": " + detail);
        return;
      }
      termLog(
        "[shell] exit_code=" +
          data.exit_code +
          " timed_out=" +
          data.timed_out +
          " cwd=" +
          (data.cwd || working_directory)
      );
      if (data.stdout) termLog("--- stdout ---\n" + String(data.stdout).slice(0, 8000));
      if (data.stderr) termLog("--- stderr ---\n" + String(data.stderr).slice(0, 4000));
      if (!data.stdout && !data.stderr) termLog("(no output)");
    } catch (err) {
      termLog("[shell] " + String(err));
    } finally {
      el.btnTermRun.disabled = false;
    }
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

  function linkifyPaths(text) {
    return esc(text).replace(
      /([A-Za-z0-9_.\-]+\/[A-Za-z0-9_./\-]+\.[A-Za-z0-9]+)/g,
      '<span class="path-link" data-path="$1">$1</span>'
    );
  }

  function bindPathLinks(root) {
    root.querySelectorAll(".path-link").forEach((node) => {
      node.onclick = (ev) => {
        ev.preventDefault();
        const p = node.getAttribute("data-path");
        if (p) openWorkspacePath(p);
      };
    });
  }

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
    line.innerHTML = linkifyPaths(text);
    bindPathLinks(line);
    t.body.appendChild(line);
    const sum = t.think.querySelector(".think-summary");
    if (sum) sum.textContent = "思考中 · " + t.steps + " 步…";
    t.think.open = true;
    scrollBottom();
  }

  function collapseThink() {
    if (!turn) return;
    const t = turn;
    const sum = t.think.querySelector(".think-summary");
    if (sum) sum.textContent = t.steps > 0 ? "已思考 · " + t.steps + " 步" : "思考过程";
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
      (data.proposal && (data.proposal.diff_text || data.proposal.preview_text)) ||
      "";
    const mcp = data.mcp_target || (data.proposal && data.proposal.mcp_target) || "";
    const risk =
      data.risk ||
      (data.proposal && data.proposal.verdict && data.proposal.verdict.risk) ||
      "";
    const pathOnly =
      data.path || (data.proposal && data.proposal.path) || "";
    d.innerHTML =
      '<div class="hitl-title">待确认 · ' +
      esc(tool) +
      (pathOnly
        ? ' · <span class="path-link" data-path="' + esc(pathOnly) + '">' + esc(pathOnly) + "</span>"
        : "") +
      "</div>" +
      '<div class="hitl-body">' +
      linkifyPaths("path/cmd: " + pathCmd) +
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
    bindPathLinks(d);
    const note = d.querySelector(".note");
    d.querySelector(".hitl-ok").onclick = () => {
      resumeHitl("approve", note.value || "");
      d.querySelector(".hitl-actions").innerHTML =
        '<span class="hitl-ok-msg">已批准，继续运行…</span>';
    };
    d.querySelector(".hitl-no").onclick = () => {
      resumeHitl("reject", note.value || "");
      d.querySelector(".hitl-actions").innerHTML = '<span class="hitl-no-msg">已拒绝</span>';
    };
    if (turn) {
      collapseThink();
      host.appendChild(d);
    } else {
      el.timeline.appendChild(d);
    }
    if (pathOnly) openWorkspacePath(pathOnly);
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

  /**
   * 切换运行态：发送按钮随运行禁用，停止按钮相反。
   * 输入框不锁，运行中可先打草稿；sendMessage 遇 running 直接返回且不清空输入。
   */
  function setRunning(on) {
    running = on;
    el.btnSend.disabled = on;
    el.btnStop.disabled = !on;
    el.input.placeholder = on ? INPUT_PLACEHOLDER_RUNNING : INPUT_PLACEHOLDER_IDLE;
  }

  function devLog(obj) {
    if (!el.devToggle.checked) return;
    el.devFeed.textContent += (typeof obj === "string" ? obj : JSON.stringify(obj)) + "\n";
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

  function feedShellFromNode(data) {
    const logs = [].concat(data.step_logs_tail || data.step_logs || []);
    logs.forEach((line) => {
      const s = String(line);
      if (/run_shell|exit_code|stdout|stderr|write_file|list_dir/i.test(s)) {
        termLog(s.slice(0, 2000));
      }
      const m = s.match(/write_file[^\s]*\s+(\S+)/i) || s.match(/path=([^\s]+)/i);
      if (m && m[1] && m[1].indexOf("/") >= 0) {
        // 写盘后刷新树
      }
    });
    if (data.node === "tools") {
      refreshTree();
    }
  }

  function onEvent(data) {
    devLog(data);
    const t = data.type;
    if (data.thread_id) setThread(data.thread_id);
    if (data.run_id) currentRunId = data.run_id;

    if (t === "start") {
      setStatus("running", "运行中");
      if (isRealThreadId(data.thread_id)) {
        upsertSession(data.thread_id, el.timeline.querySelector(".msg.user:last-of-type")?.textContent || "新对话");
      }
      appendThinkLine("开始运行", data.run_id ? "run " + String(data.run_id).slice(0, 8) : "");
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
      feedShellFromNode(data);
      return;
    }
    if (t === "hitl_required") {
      setStatus("hitl", "等待审批");
      appendThinkLine("等待人工确认", data.tool || data.path || "");
      setRunning(false);
      closeEs();
      appendHitl(data);
      return;
    }
    if (t === "done") {
      const doneMeta = formatDoneStatus(data);
      setStatus(doneMeta.kind, doneMeta.label, doneMeta.detail);
      if (data.verification || doneMeta.detail) {
        appendThinkLine(
          "收尾状态",
          doneMeta.label + (doneMeta.detail ? " — " + doneMeta.detail : "")
        );
      }
      if (data.answer || data.final_answer) {
        const ans = data.answer || data.final_answer || "";
        const cur = turn && turn.answer.textContent.trim();
        if (!cur) setAnswerText(ans);
        else if (ans && !cur.includes(ans.slice(0, Math.min(40, ans.length)))) setAnswerText(ans);
      }
      feedShellFromNode(data);
      refreshTree();
      finishTurn();
      setRunning(false);
      closeEs();
      upsertSession(currentThread, data.answer || data.end_reason || doneMeta.label);
      return;
    }
    if (t === "cancelled") {
      setStatus(
        "cancelled",
        "已取消 · 未验证",
        data.verification_reason || data.reason || "任务已取消，未完成验证"
      );
      appendThinkLine("收尾状态", "已取消 · 未验证");
      finishTurn();
      setRunning(false);
      closeEs();
      return;
    }
    if (t === "error") {
      setStatus("error", "错误");
      appendThinkLine("错误", data.error || data.message || "");
      termLog("[error] " + (data.error || data.message || ""));
      if (turn) {
        turn.answer.textContent =
          (turn.answer.textContent ? turn.answer.textContent + "\n\n" : "") +
          "错误：" +
          (data.error || data.message || JSON.stringify(data));
      } else {
        ensureTurn();
        turn.answer.textContent = "错误：" + (data.error || data.message || "");
      }
      finishTurn();
      setRunning(false);
      closeEs();
      return;
    }
    if (t === "hitl_resumed") {
      setStatus("running", "审批后续跑");
      setRunning(true);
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
      termLog("[sse] connection interrupted");
      if (turn) turn.answer.textContent = turn.answer.textContent || "连接中断";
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
    // 尚无真实 thread 时不写侧栏；等 SSE start 带回 UUID 再 upsert
    if (isRealThreadId(currentThread)) upsertSession(currentThread, text);
    const q = new URLSearchParams();
    q.set("message", text);
    q.set("max_steps", String(el.maxSteps.value || 12));
    if (isRealThreadId(currentThread)) q.set("thread_id", currentThread);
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
      termLog("[cancel] requested");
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
      "<p>对话在左、工作区在右。Enter 发送，Shift+Enter 换行。HITL 中的 path 可点开编辑器。</p>" +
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
    if (!isRealThreadId(tid)) {
      appendThinkLine("无效会话", "已忽略占位 thread_id " + THREAD_PLACEHOLDER);
      scrubInvalidSessions();
      renderSessions();
      return;
    }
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

  /* —— IDE：树 / 编辑器 —— */

  function initMonaco() {
    if (typeof require === "undefined") {
      useFallbackEditor = true;
      el.monacoHost.hidden = true;
      el.editorFallback.hidden = false;
      return;
    }
    try {
      require.config({
        paths: { vs: "https://cdn.jsdelivr.net/npm/monaco-editor@0.45.0/min/vs" },
      });
      require(["vs/editor/editor.main"], function () {
        monacoReady = true;
        monacoEditor = window.monaco.editor.create(el.monacoHost, {
          value: "",
          language: "plaintext",
          theme: "vs-dark",
          automaticLayout: true,
          minimap: { enabled: false },
          fontSize: 13,
          readOnly: false,
        });
        monacoEditor.onDidChangeModelContent(function () {
          el.btnSaveFile.disabled = !openFilePath;
        });
      }, function () {
        useFallbackEditor = true;
        el.monacoHost.hidden = true;
        el.editorFallback.hidden = false;
      });
    } catch (_) {
      useFallbackEditor = true;
      el.monacoHost.hidden = true;
      el.editorFallback.hidden = false;
    }
  }

  function guessLang(path) {
    const p = (path || "").toLowerCase();
    if (p.endsWith(".py")) return "python";
    if (p.endsWith(".js")) return "javascript";
    if (p.endsWith(".ts")) return "typescript";
    if (p.endsWith(".json")) return "json";
    if (p.endsWith(".md")) return "markdown";
    if (p.endsWith(".html")) return "html";
    if (p.endsWith(".css")) return "css";
    return "plaintext";
  }

  function setEditorContent(text, path) {
    if (useFallbackEditor || !monacoEditor) {
      el.editorFallback.hidden = false;
      el.monacoHost.hidden = true;
      el.editorFallback.value = text;
    } else {
      el.editorFallback.hidden = true;
      el.monacoHost.hidden = false;
      const model = monacoEditor.getModel();
      monacoEditor.setValue(text);
      if (window.monaco && model) {
        window.monaco.editor.setModelLanguage(model, guessLang(path));
      }
    }
  }

  function getEditorContent() {
    if (useFallbackEditor || !monacoEditor) return el.editorFallback.value;
    return monacoEditor.getValue();
  }

  /**
   * 返回文件树条目的图标 HTML（span.ico + 内联 SVG）。
   * @param {{ kind?: string, name?: string } | "up"} entry 目录/文件条目，或 "up" 表示返回上级
   */
  function fileIcon(entry) {
    if (entry === "up") return '<span class="ico ico-up">' + SVG_UP + "</span>";
    if (entry.kind === "dir") return '<span class="ico ico-dir">' + SVG_FOLDER + "</span>";
    const name = String(entry.name || "");
    const dot = name.lastIndexOf(".");
    const ext = dot > 0 ? name.slice(dot + 1).toLowerCase() : "";
    const type = FILE_ICON_TYPES[ext] || "file";
    const svg = type === "img" ? SVG_IMAGE : SVG_FILE;
    return '<span class="ico ico-' + type + '">' + svg + "</span>";
  }

  async function refreshTree(path) {
    const p = path == null ? treePath : path;
    treePath = p || ".";
    el.fileTree.innerHTML = '<div class="tree-empty">加载中…</div>';
    try {
      const r = await fetch("/workspace/tree?path=" + encodeURIComponent(treePath));
      const data = await r.json();
      if (!r.ok) {
        el.fileTree.innerHTML =
          '<div class="tree-empty">错误：' + esc(data.detail || r.status) + "</div>";
        return;
      }
      el.fileTree.innerHTML = "";
      if (treePath !== ".") {
        const up = document.createElement("button");
        up.type = "button";
        up.className = "tree-item";
        up.innerHTML = fileIcon("up") + "<span>..</span>";
        up.onclick = () => {
          const parts = treePath.split("/").filter(Boolean);
          parts.pop();
          refreshTree(parts.length ? parts.join("/") : ".");
        };
        el.fileTree.appendChild(up);
      }
      (data.entries || []).forEach((e) => {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "tree-item" + (e.path === openFilePath ? " active" : "");
        b.innerHTML = fileIcon(e) + "<span>" + esc(e.name) + "</span>";
        b.onclick = () => {
          if (e.kind === "dir") refreshTree(e.path);
          else openWorkspacePath(e.path);
        };
        el.fileTree.appendChild(b);
      });
      if (!(data.entries || []).length) {
        el.fileTree.innerHTML += '<div class="tree-empty">（空目录）</div>';
      }
    } catch (err) {
      el.fileTree.innerHTML = '<div class="tree-empty">' + esc(String(err)) + "</div>";
    }
  }

  /**
   * 打开工作区文件到 Monaco / 降级编辑器（HITL path 联动入口）。
   * @param {string} path
   */
  async function openWorkspacePath(path) {
    if (!path) return;
    el.app.classList.remove("ide-collapsed");
    localStorage.setItem(IDE_KEY, "1");
    try {
      const r = await fetch("/workspace/file?path=" + encodeURIComponent(path));
      const data = await r.json();
      if (!r.ok) {
        termLog("[workspace] open fail: " + (data.detail || r.status));
        return;
      }
      openFilePath = data.path || path;
      el.editorPath.textContent = openFilePath;
      setEditorContent(data.content || "", openFilePath);
      el.btnSaveFile.disabled = false;
      refreshTree(treePath);
      termLog("[workspace] opened " + openFilePath);
    } catch (err) {
      termLog("[workspace] " + String(err));
    }
  }

  async function saveOpenFile() {
    if (!openFilePath) return;
    const content = getEditorContent();
    try {
      const r = await fetch("/workspace/file", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: openFilePath, content: content }),
      });
      const data = await r.json();
      if (!r.ok) {
        termLog("[workspace] save fail: " + (data.detail || r.status));
        return;
      }
      termLog("[workspace] saved " + openFilePath);
      refreshTree(treePath);
    } catch (err) {
      termLog("[workspace] " + String(err));
    }
  }

  function toggleIde() {
    const collapsed = el.app.classList.toggle("ide-collapsed");
    localStorage.setItem(IDE_KEY, collapsed ? "0" : "1");
  }

  // bindings
  el.btnSend.onclick = () => sendMessage();
  el.btnStop.onclick = () => stopRun();
  el.btnNew.onclick = () => newChat();
  el.devToggle.onchange = () => {
    el.devDrawer.hidden = !el.devToggle.checked;
  };
  el.btnTreeRefresh.onclick = () => refreshTree();
  el.btnSaveFile.onclick = () => saveOpenFile();
  el.btnToggleIde.onclick = () => toggleIde();
  el.btnTermToggle.onclick = () => el.termPanel.classList.toggle("collapsed");
  el.btnTermClear.onclick = () => {
    el.termFeed.textContent = "";
  };
  el.btnTermRun.onclick = () => runWorkspaceShell();
  el.termCmd.addEventListener("keydown", (ev) => {
    if (ev.key !== "Enter") return;
    ev.preventDefault();
    runWorkspaceShell();
  });
  el.editorFallback.addEventListener("input", () => {
    el.btnSaveFile.disabled = !openFilePath;
  });
  el.input.addEventListener("keydown", (ev) => {
    if (ev.key !== "Enter") return;
    if (ev.shiftKey) return;
    ev.preventDefault();
    sendMessage();
  });

  // expose for tests / console
  window.openWorkspacePath = openWorkspacePath;

  bindExamples();
  scrubInvalidSessions();
  setThread(currentThread);
  renderSessions();
  if (currentThread) setStatus("idle", "续聊就绪");
  if (localStorage.getItem(IDE_KEY) === "0") el.app.classList.add("ide-collapsed");
  initMonaco();
  refreshTree(".");
  termLog("[ready] FE-CHAT-B workspace panel");
})();
