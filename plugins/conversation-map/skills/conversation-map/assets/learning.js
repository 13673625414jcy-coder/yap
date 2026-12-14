// 回放只使用已公开的记录。工具参数与结果留到用户主动展开后再读。
const learning = (() => {
  const categories = ["执行失败", "用户纠正", "判断错误"];
  const labels = { question: "用户提问", commentary: "公开说明", plan: "执行计划", answer: "Codex 回复" };
  const tools = {
    commandExecution: "终端命令", fileChange: "文件变更", mcpToolCall: "插件工具",
    dynamicToolCall: "动态工具", collabToolCall: "协作工具", collabAgentToolCall: "协作工具",
    webSearch: "网页搜索", imageView: "查看图片", imageGeneration: "生成图片", sleep: "等待",
  };
  const muted = text => element("p", "st-muted", text);
  const tag = text => element("span", "st-tag", text);
  const stepId = step => step.tool?.id || step.id || "";
  const stepKind = step => step.tool ? tools[step.tool.type] || "工具" : labels[step.kind];
  const nonzero = tool => Number.isInteger(tool.exitCode) && tool.exitCode !== 0;
  const failed = step => step.tool && (["failed", "declined", "interrupted", "cancelled", "canceled"].includes(step.tool.status)
    || nonzero(step.tool));
  const sameTurn = (note, node) => note.threadId === node.lane.thread.id && note.turnId === node.turn.id;
  const notesForMap = () => studio.data.mistakes.filter(note =>
    typeof note?.id === "string" && typeof note.title === "string" && categories.includes(note.category));

  function button(label, action, variant = "") {
    const control = makeAction(label, action);
    control.className = "st-btn " + variant;
    return control;
  }

  function choices(name, items, value) {
    const menu = element("select", "");
    menu.setAttribute("aria-label", name);
    for (const text of items) menu.append(new Option(text, text));
    menu.value = value;
    return menu;
  }

  function timeLabel(ms) {
    if (!Number.isFinite(ms) || ms < 0) return "无耗时记录";
    if (ms < 1000) return Math.round(ms) + " 毫秒";
    if (ms < 60000) return (ms / 1000).toFixed(1) + " 秒";
    return Math.floor(ms / 60000) + " 分 " + Math.floor(ms % 60000 / 1000) + " 秒";
  }

  function duration(item) {
    if (Number.isFinite(item.durationMs) && item.durationMs >= 0) return item.durationMs;
    if (Number.isFinite(item.startedAtMs) && Number.isFinite(item.completedAtMs) &&
        item.completedAtMs >= item.startedAtMs) return item.completedAtMs - item.startedAtMs;
    return null;
  }

  function offsetLabel(step, turn) {
    const at = step.tool?.startedAtMs ?? step.startedAtMs;
    if (!Number.isFinite(at) || !Number.isFinite(turn.startedAtMs) || at < turn.startedAtMs) return "";
    const seconds = Math.floor((at - turn.startedAtMs) / 1000);
    return [Math.floor(seconds / 60), seconds % 60].map(n => String(n).padStart(2, "0")).join(":");
  }

  function summary(step) {
    if (step.tool) return step.tool.name || stepKind(step);
    return (step.text || "").trim().replace(/\s+/g, " ").slice(0, 110) || stepKind(step);
  }

  function failureLabel(step) {
    if (nonzero(step.tool)) return "退出码 " + step.tool.exitCode;
    return ({ declined: "已拒绝", cancelled: "已取消", canceled: "已取消", interrupted: "已中断" })[step.tool.status] || "失败";
  }

  // 不保存工具输出和提问正文，只保留来源、用户确认的标题和复盘笔记。
  function editor(root, note, saved, cancel) {
    const box = element("div", "st-panel st-stack learn-editor");
    const title = element("input", "");
    title.type = "text";
    title.placeholder = "写下值得回看的问题";
    title.setAttribute("aria-label", "错题标题");
    title.value = note.title;
    title.maxLength = 120;
    const body = element("textarea", "");
    body.rows = 4;
    body.setAttribute("aria-label", "复盘笔记");
    body.placeholder = "当时哪里出错？下次可以先验证什么？";
    body.value = note.note || "";
    body.maxLength = 3000;
    const row = element("div", "st-row");
    const category = choices("错题分类", categories, note.category);
    const status = choices("复盘状态", ["待复盘", "已复盘"], note.status || "待复盘");
    row.append(category, status);
    const actions = element("div", "st-row");
    const save = button(note.id ? "保存修改" : "记入错题本", async () => {
      if (!title.value.trim()) { title.focus(); return; }
      const next = { ...note, id: note.id || requestKey(), title: title.value.trim(),
        note: body.value.trim(), status: status.value, category: category.value,
        updatedAt: Date.now() };
      const notes = studio.data.mistakes;
      const updated = note.id ? notes.map(entry => entry.id === note.id ? next : entry) : [next, ...notes];
      save.disabled = close.disabled = true;
      try {
        if (await studio.save("mistakes", updated) && root.isConnected) saved(next);
      } finally {
        save.disabled = close.disabled = false;
      }
    }, "primary");
    const close = button("取消", cancel);
    title.addEventListener("input", () => { save.disabled = !title.value.trim(); });
    actions.append(save, close, muted("保存在本机，不发送给 Agent。"));
    box.append(row, title, body, actions);
    root.replaceChildren(box);
    title.focus();
    title.select();
  }

  function newNote(node, step) {
    const category = failed(step) ? categories[0] : step.kind === "question" ? categories[1] : categories[2];
    const tool = step.tool;
    return { ...studio.ref(node), kind: step.kind, itemId: stepId(step), toolType: tool?.type || "",
      title: stepKind(step) + " · " + (failed(step) ? failureLabel(step) : turnTitle(node.turn)).slice(0, 90),
      category, createdAt: Date.now() };
  }

  function notebook(root, node) {
    const controls = element("div", "st-row");
    const filter = choices("筛选错题分类", ["全部分类", ...categories], "全部分类");
    const status = choices("筛选复盘状态", ["全部状态", "待复盘", "已复盘"], "全部状态");
    const search = element("input", "learn-search");
    search.type = "search";
    search.placeholder = "搜索标题或笔记";
    search.setAttribute("aria-label", search.placeholder);
    const form = element("div", "");
    form.hidden = true;
    const stats = element("div", "st-stack");
    const list = element("div", "st-stack");
    function edit(note) {
      form.hidden = false;
      controls.hidden = list.hidden = true;
      const close = () => {
        form.hidden = true;
        form.replaceChildren();
        controls.hidden = list.hidden = false;
        update();
      };
      editor(form, note, () => {
        filter.selectedIndex = status.selectedIndex = 0;
        search.value = "";
        close();
      }, close);
    }
    controls.append(filter, status, search);
    if (node?.turn && !node.turn.pending) {
      controls.append(button("记录本轮", () => edit(newNote(node, { kind: "answer" })), "primary"));
    }
    root.append(stats, controls, form, list);
    filter.addEventListener("change", update);
    status.addEventListener("change", update);
    search.addEventListener("input", update);
    function update() {
      const notes = notesForMap();
      const counts = element("div", "st-row");
      counts.append(element("strong", "", "共 " + notes.length + " 条"), ...categories.map(category =>
        tag(category + " " + notes.filter(note => note.category === category).length)));
      stats.replaceChildren(counts);
      const types = new Map();
      for (const note of notes) {
        if (note.toolType) {
          const name = tools[note.toolType] || "其他工具";
          types.set(name, (types.get(name) || 0) + 1);
        }
      }
      const repeats = [...types].filter(([, n]) => n > 1).sort((a, b) => b[1] - a[1]);
      if (repeats.length) stats.append(muted("多次记录的工具类型 · " +
        repeats.map(([name, count]) => name + " " + count + " 条").join("、")));
      const query = search.value.trim().toLocaleLowerCase();
      const matches = notes.filter(note => (!filter.selectedIndex || note.category === filter.value)
        && (!status.selectedIndex || note.status === status.value)
        && (note.title + " " + note.note).toLocaleLowerCase().includes(query));
      list.replaceChildren();
      if (!matches.length) list.append(element("div", "st-empty", notes.length ? "没有匹配的记录。" :
        "暂未收录错题。可以直接记录本轮，或在执行回放里选中具体步骤，把失误和纠正方法一起留下。"));
      for (const note of matches.sort((a, b) => b.updatedAt - a.updatedAt)) {
        const item = element("article", "st-panel st-stack");
        const target = studio.find(note.threadId, note.turnId);
        const meta = element("div", "st-row");
        meta.append(tag(note.category), tag(note.status), muted(new Date(note.createdAt).toLocaleDateString()));
        item.append(meta, element("h3", "", note.title));
        if (note.note) item.append(element("p", "learn-note", note.note));
        const row = element("div", "st-row");
        if (target) {
          item.append(muted(sourceName(target)));
          row.append(button("回放原步骤", () => studio.go("replay", target, { itemId: note.itemId, kind: note.kind, index: note.index })),
            button("定位卡片", () => studio.jump(target)));
        } else item.append(muted("来源未在当前地图载入，可载入更早轮次后再回看。"));
        const remove = button("删除", () => {
          const confirm = button("确认删除", async () => {
            confirm.disabled = back.disabled = true;
            try {
              const next = studio.data.mistakes.filter(entry => entry.id !== note.id);
              if (await studio.save("mistakes", next) && root.isConnected) update();
            } finally {
              confirm.disabled = back.disabled = false;
            }
          }, "danger");
          const back = button("取消", update);
          row.replaceChildren(muted("仅删除这条错题，保留对话记录。"), confirm, back);
        }, "danger");
        row.append(button("编辑", () => edit(note)), remove);
        item.append(row);
        list.append(item);
      }
    }
    update();
  }

  function analysis(root, node, turn, steps) {
    const calls = steps.map((step, index) => ({ step, index, tool: step.tool })).filter(entry => entry.tool);
    const problems = calls.filter(({ step }) => failed(step));
    const reads = new Map();
    const changes = new Set();
    for (const { tool, index } of calls) {
      for (const path of new Set(tool.readPaths || [])) {
        if (!reads.has(path)) reads.set(path, []);
        reads.get(path).push(index);
      }
      for (const path of tool.changedPaths || []) changes.add(path);
    }
    const repeated = [...reads].filter(([, refs]) => refs.length > 1)
      .sort((a, b) => b[1].length - a[1].length);
    const count = repeated.reduce((sum, [, refs]) => sum + refs.length - 1, 0);
    const notes = notesForMap().filter(note => sameTurn(note, node));
    const metrics = element("div", "learn-metrics");
    const values = [
      ["本轮耗时", timeLabel(duration(turn))], ["工具调用", calls.length],
      ["执行命令", calls.filter(entry => entry.tool.type === "commandExecution").length],
      ["异常记录", problems.length], ["读取文件", Math.max(reads.size, turn.activity?.readFiles || 0)],
      ["重复读取", count], ["变更文件", Math.max(changes.size, turn.activity?.changedFiles || 0)],
      ["用户纠正", notes.filter(entry => entry.category === categories[1]).length],
    ];
    for (const [key, value] of values) {
      const metric = element("div", "");
      metric.append(muted(key), element("strong", "", value));
      if (key === "异常记录" && value) metric.classList.add("learn-error");
      metrics.append(metric);
    }
    root.append(metrics, muted("统计本轮公开记录。读取只计 Codex 明确标注的成功读取，同一文件在不同命令中再次读取算一次重复。用户纠正按错题本中手动标记的条数统计。"));
    const jump = index => studio.go("replay", node, { itemId: stepId(steps[index]), index });
    function group(title, empty) {
      const area = element("div", "st-panel learn-group");
      area.append(element("h3", "", title));
      if (empty) area.append(muted(empty));
      root.append(area);
      return area;
    }
    function actionRow({ step, index }, value) {
      const row = button("", () => jump(index), "learn-row");
      row.append(element("span", "", "第 " + (index + 1) + " 步"), element("span", "learn-ellipsis", summary(step)), tag(value));
      row.title = "回放 · " + summary(step);
      return row;
    }
    const errors = group("异常与中断", problems.length ? "" : "未记录工具失败、中断或非零退出码。");
    if (problems.length) {
      const commandCount = problems.filter(entry => entry.tool.type === "commandExecution").length;
      errors.append(muted("命令异常 " + commandCount + " 次 · 其他工具异常 " + (problems.length - commandCount) + " 次"));
    }
    for (const entry of problems) errors.append(actionRow(entry, failureLabel(entry.step)));
    if (problems.some(entry => nonzero(entry.tool))) errors.append(muted("非零退出码可能表示搜索无结果，需结合工具输出判断。"));
    const timed = calls.filter(entry => duration(entry.tool) !== null)
      .sort((a, b) => duration(b.tool) - duration(a.tool));
    const longest = group("最耗时的调用", timed.length ? "" : "没有可比较的计时数据。");
    for (const entry of timed.slice(0, 3)) longest.append(actionRow(entry, timeLabel(duration(entry.tool))));
    if (timed.length) longest.append(muted("共 " + timed.length + " 次有计时记录。点任一步查看原始记录。"));
    const files = group("重复读取的文件", repeated.length ? "" : "未识别出跨命令的重复读取。");
    for (const [path, indices] of repeated) {
      const details = element("details", "");
      details.append(element("summary", "", indices.length + " 次 · " + path));
      const refs = element("div", "st-row");
      for (const index of indices) refs.append(button("第 " + (index + 1) + " 步", () => jump(index)));
      details.append(refs);
      files.append(details);
    }
    const actions = element("div", "st-row");
    actions.append(button("从头回放", () => jump(0)), button("打开错题本", () => studio.go("mistakes", node)));
    root.append(actions);
  }

  function replay(root, node, turn, steps, focus) {
    const { threadId, turnId } = studio.ref(node);
    let position = 0;
    if (focus.itemId) position = steps.findIndex(step => stepId(step) === focus.itemId);
    else if (Number.isInteger(focus.index)) position = focus.index;
    else if (focus.kind) position = steps.findIndex(step => step.kind === focus.kind);
    if (!steps[position] || (focus.kind && steps[position].kind !== focus.kind)) {
      root.append(muted("没找到原步骤，先显示本轮开头。"));
      position = 0;
    }
    let timer = null;
    let playing = false;
    const guesses = new Map();
    const last = steps.length - 1;
    const controls = element("div", "st-row learn-controls");
    const previous = button("上一步", () => seek(position - 1));
    const next = button("下一步", () => seek(position + 1));
    const play = button("播放", () => {
      if (playing) { pause(); return; }
      playing = true;
      if (position === last) show(0);
      else schedule();
    }, "primary");
    const speed = choices("播放速度", ["0.5×", "1×", "2×", "4×"], "1×");
    speed.addEventListener("change", () => { if (playing) schedule(); });
    function option(text, title) {
      const label = element("label", "learn-option");
      label.title = title;
      const check = element("input", "");
      check.type = "checkbox";
      label.append(check, text);
      controls.append(label);
      return check;
    }
    controls.append(previous, play, next, speed);
    const skip = option("跳过重复", "连续成功且输入相同的调用只播放第一次。仍可逐步查看。");
    const study = option("学习模式", "只显示走过的步骤。工具出现异常时暂停，先猜一猜下一步。");
    const counter = element("strong", "");
    const pace = muted("1× 每步 2.5 秒 · 时间标记为相对本轮开始的偏移");
    const progress = element("progress", "");
    progress.setAttribute("aria-label", "回放进度");
    progress.max = steps.length;
    const summaryLine = element("div", "st-row");
    summaryLine.append(counter, pace);
    const player = element("div", "learn-player");
    const rail = element("div", "learn-rail");
    rail.setAttribute("aria-label", "步骤列表");
    const pane = element("div", "st-panel st-stack learn-step");
    const form = element("div", "");
    form.hidden = true;
    player.append(rail, pane);
    const view = element("div", "st-stack learn-view");
    view.append(controls, summaryLine, progress, player);
    root.append(view, form);

    const rows = steps.map((step, index) => {
      const action = button("", () => seek(index), "learn-line");
      const prefix = element("span", "learn-number", String(index + 1));
      const label = element("span", "learn-ellipsis", summary(step));
      const at = element("span", "learn-at", offsetLabel(step, turn));
      action.append(prefix, label, at);
      if (failed(step)) {
        action.classList.add("learn-problem");
        at.textContent = failureLabel(step);
      }
      action.title = summary(step);
      rail.append(action);
      return action;
    });

    function pause() {
      clearTimeout(timer);
      playing = false;
      play.textContent = position === last ? "重播" : "播放";
    }

    function schedule() {
      clearTimeout(timer);
      play.textContent = "暂停";
      timer = setTimeout(() => {
        if (!view.isConnected || view.hidden || view.closest("dialog")?.open === false || document.hidden || !playing) {
          pause();
          return;
        }
        let target = position + 1;
        const step = steps[position];
        if (skip.checked && step.tool?.repeatKey && step.tool.status === "completed" && !failed(step)) {
          while (target < last && steps[target].tool?.repeatKey === step.tool.repeatKey &&
            steps[target].tool.status === "completed" && !failed(steps[target])) target++;
        }
        show(target);
      }, 2500 / parseFloat(speed.value));
    }

    function seek(index) {
      pause();
      show(index);
    }

    function challenge(index) {
      const quiz = element("div", "st-stack learn-quiz");
      quiz.append(element("strong", "", "如果由你来处理这个异常，下一步会怎么做？"));
      const input = element("textarea", "");
      input.rows = 2;
      input.maxLength = 600;
      input.placeholder = "写下猜想，或直接揭晓。内容不会发送或保存。";
      input.setAttribute("aria-label", "我的猜想");
      input.value = guesses.get(index) || "";
      input.addEventListener("input", () => guesses.set(index, input.value));
      const reveal = button("揭晓下一步", () => seek(index + 1), "primary");
      quiz.append(input, reveal);
      pane.append(quiz);
    }

    function show(index) {
      const step = steps[index];
      if (!step) return;
      rows[position].removeAttribute("aria-current");
      position = index;
      const quiz = study.checked && failed(step) && index < last &&
        (index + 1 !== last || Boolean(turn.answer));
      if (quiz || index === last) pause();
      previous.disabled = index === 0;
      next.disabled = index === last || quiz;
      play.disabled = Boolean(quiz);
      progress.value = index + 1;
      counter.textContent = "第 " + (index + 1) + " / " + steps.length + " 步";
      // 学习模式不提前显示后续命令的标题、错误状态或结论。
      for (const [i, row] of rows.entries()) {
        const hidden = study.checked && i > index;
        if (row.hidden !== hidden) row.hidden = hidden;
      }
      const selected = rows[index];
      selected.setAttribute("aria-current", "step");
      const frame = rail.getBoundingClientRect();
      const rect = selected.getBoundingClientRect();
      if (rect.bottom > frame.bottom || rect.top < frame.top) {
        rail.scrollTop += rect.top - frame.top - (frame.height - rect.height) / 2;
      }
      const header = element("div", "st-row");
      header.append(element("h3", "", stepKind(step)));
      if (failed(step)) header.append(element("strong", "learn-error", failureLabel(step)));
      if (step.kind === "answer") header.append(tag(statusLabels[turn.status] || "已记录"));
      addEventTime(header, step.tool?.startedAtMs ?? step.startedAtMs);
      pane.replaceChildren(header);
      const guess = guesses.get(index - 1)?.trim();
      if (guess && study.checked) pane.append(element("p", "learn-note st-muted", "我的猜想 · " + guess));
      if (step.tool) {
        if (!failed(step)) header.append(tag(statusLabels[step.tool.status] || "已记录"));
        if (duration(step.tool) !== null) header.append(muted(timeLabel(duration(step.tool))));
        const entry = makeToolEntry(step.tool, threadId, turnId);
        entry.addEventListener("toggle", () => { if (entry.open && entry.isConnected) pause(); });
        pane.append(entry, muted("展开工具名查看已记录的参数和结果。"));
        const files = [...new Set(step.tool.changedPaths || [])];
        if (files.length) {
          const actions = element("div", "st-row");
          for (const target of files) {
            const history = button("查看演变 · " + target.split(/[/\\]/).pop(), () => studio.go("history", node, { target }));
            history.title = target;
            actions.append(history);
          }
          pane.append(actions);
        }
      } else if (step.kind === "plan" || step.kind === "commentary") {
        const item = makePublicNote(step, threadId, turnId);
        item.querySelector("strong")?.remove();
        item.addEventListener("click", pause);
        pane.append(item);
      } else {
        const text = element("div", "learn-note");
        text.textContent = step.text || (step.kind === "question" ? "未记录提问正文。" :
          missingTurnReply(turn) || "未记录回复正文。");
        pane.append(text);
      }
      if (quiz) challenge(index);
      const actions = element("div", "st-row");
      const note = notesForMap().find(entry => sameTurn(entry, node) && entry.kind === step.kind &&
        (stepId(step) ? entry.itemId === stepId(step) : entry.index === index));
      actions.append(button(note ? "编辑错题" : "记入错题本", () => {
        pause();
        view.hidden = true;
        form.hidden = false;
        const close = () => {
          form.replaceChildren();
          form.hidden = true;
          view.hidden = false;
          show(index);
        };
        editor(form, note || { ...newNote(node, step), index }, close, close);
      }));
      if (step.tool?.id) actions.append(button("用作证据", () => studio.go("evidence", node, { itemId: step.tool.id })));
      if (!study.checked || index === last) actions.append(button("行为分析", () => studio.go("analysis", node)));
      pane.append(actions);
      pane.scrollTop = 0;
      if (playing) schedule();
      else pause();
    }

    study.addEventListener("change", () => seek(position));
    show(position);
  }

  async function render(root, node, section, focus = {}) {
    const content = element("div", "st-stack learn-main");
    root.append(content);
    if (section === "mistakes") { notebook(content, node); return; }
    if (!node?.turn || node.turn.pending) {
      content.append(element("p", "st-empty", "请选择一轮已保存的对话。"));
      return;
    }
    content.append(muted("正在读取本轮的公开说明与工具记录…"));
    try {
      const [turn, events] = await Promise.all([studio.turn(node), studio.records(node)]);
      if (!content.isConnected) return;
      const steps = [
        { kind: "question", text: mergeQuestionText(turn.question), startedAtMs: turn.startedAtMs },
        ...events,
        { kind: "answer", text: turn.answer, startedAtMs: turn.completedAtMs },
      ];
      content.replaceChildren();
      if (turn.status === "inProgress") content.append(muted("本轮正在进行，当前只显示打开时的记录。"));
      if (turn.bodyOmitted) content.append(muted("本轮部分提问或回复可能被截断。"));
      if (section === "analysis") analysis(content, node, turn, steps);
      else replay(content, node, turn, steps, focus);
    } catch (error) {
      if (!content.isConnected) return;
      content.replaceChildren(muted(error.message || "没有读到本轮记录。"),
        button("重试", () => studio.go(section, node, focus)));
    }
  }

  return { render };
})();
