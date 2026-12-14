// 决策、证据和文件历史只引用本地图里的公开记录，候选项未经确认不写入。
const trust = (() => {
  const source = ref => studio.find(ref.threadId, ref.turnId);
  const short = (text, n = 90) => text.length > n ? text.slice(0, n) + "…" : text;
  const time = value => value ? new Date(value).toLocaleString() : "时间未知";
  const basename = path => path.split(/[/\\]/).at(-1) || path;
  const action = (label, run, style = "") => {
    const button = makeAction(label, run);
    button.className = "st-btn " + style;
    return button;
  };
  function block(cls, ...items) {
    const box = element("div", cls);
    box.append(...items);
    return box;
  }
  const row = (...items) => block("st-row", ...items);
  const hint = text => element("p", "st-muted", text);
  const tag = text => element("span", "st-tag", text);
  function fold(title, ...items) {
    const box = element("details", "trust-fold");
    box.append(element("summary", "", title), ...items);
    return box;
  }
  function choice(items, initial) {
    const select = element("select", "");
    for (const [value, label] of items) select.add(new Option(label, value));
    if (initial !== undefined) select.value = initial;
    return select;
  }
  function field(label, input) {
    const wrap = element("label", "trust-field", label);
    wrap.append(input);
    return wrap;
  }
  function textBox(value, placeholder, maxLength) {
    const input = element("textarea", "");
    input.rows = 3;
    input.maxLength = maxLength;
    input.value = value || "";
    input.placeholder = placeholder;
    return input;
  }
  function jump(node) {
    if (!node) return hint("来源轮次未载入");
    const button = action("定位原卡片", () => studio.jump(node));
    button.title = sourceName(node);
    return button;
  }
  function records(section) {
    return (studio.data?.[section] || []).filter(item => typeof item?.title === "string" && typeof item.id === "string" &&
      typeof item.threadId === "string" && typeof item.turnId === "string" && Array.isArray(item.refs) &&
      item.refs.every(ref => ref && typeof ref.turnId === "string" && typeof ref.threadId === "string" &&
        (ref.kind !== "file" || typeof ref.target === "string")));
  }
  function decisionState() {
    const items = records("decisions");
    const replacements = new Map(items.filter(item => item.replaces).map(item => [item.replaces, item]));
    const active = items.filter(item => item.status === "active" && !replacements.has(item.id));
    return { replacements, active };
  }
  function activeText() {
    return decisionState().active.map(item => "- " + item.title + (item.note ? "（" + item.note + "）" : "")).join("\n");
  }
  function candidates(nodes, decision, items) {
    const seen = new Set(items.map(item => item.title));
    const results = [];
    for (const node of nodes) {
      const { question, answer } = node.turn;
      const asks = [readableQuestion(question), ...annotationNotes(question).map(note => note?.annotation || "")];
      for (const [kind, message] of [["question", asks.join("\n")], ["answer", answer || ""]]) {
        if (!decision && kind === "question") continue;
        const signal = !decision ? /(?:已(?:经)?(?:完成|实现|安装|上线|生效|启用|部署|修[复好]|解决|验证|通过|确认|更新|发布|发出|写入|支持|移除|恢复|创建|合并|加入|添加|改|删|提交|找到)|成功|验证通过|测试通过|原因是|结论是|确认了|可以正常|已经.{1,12}了)/ :
          kind === "question" ? /(?:去掉|删掉|删除|取消|移除|改成|改为|调整为|换成|采用|保留|选择|决定|继续用|不用|不再|先别|不要|就按|改一下|默认|只要|需要|希望|我们就|增加|新增|加个|添加|加上|支持)/ :
            /(?:最终采用|决定|选定|确定采用|确认采用|调整为|改为|改成|按你的要求)/;
        const text = message.replace(/ +/g, " ").replace(/[*#\x60]/g, "");
        for (const part of text.split(/[。！？!?\n]+/)) {
          const title = part.replace(/^\s*(?:[-•]|\d+[、.])?\s*/, "").trim();
          if (title.length < 4 || title.length > 250 || "|>{[".includes(title[0]) || !signal.test(title) || seen.has(title)) continue;
          seen.add(title);
          results.push({ ...studio.ref(node), kind, title });
          break;
        }
      }
    }
    return results;
  }

  function origin(node, kind, editable = false) {
    const label = kind === "question" ? "用户提问" : "Codex 回复";
    const preview = kind === "question" ? mergeQuestionText(node.turn.question) : node.turn.answer;
    const content = element("div", "trust-excerpt", preview || "暂无正文");
    const box = fold(label + " · " + short(preview || "暂无正文", 62), content);
    if (node.turn.bodyOmitted) {
      const status = hint("这里是已载入的片段。");
      const more = action("补读正文", async () => {
        more.disabled = true;
        status.textContent = "正在读取…";
        try {
          const turn = await studio.turn(node);
          content.textContent = (kind === "question" ? mergeQuestionText(turn.question) : turn.answer) || "暂无正文";
          status.textContent = turn.bodyOmitted ? "本轮正文仍有省略。" : "";
          more.remove();
        } catch (error) {
          status.textContent = error.message || "读取失败，请重试。";
          more.disabled = false;
        }
      });
      box.append(status, more);
    }
    if (!editable) box.append(action("在回放中查看", () => studio.go("replay", node, { kind })));
    return box;
  }
  function showRef(ref) {
    const node = source(ref);
    const caption = node ? sourceName(node) : "来源未载入 · " + ref.turnId;
    const box = block("trust-ref", hint(caption));
    if (ref.kind === "tool") {
      const entry = action("查看工具记录 · " + (ref.label || ref.itemId),
        () => studio.go("replay", node, { itemId: ref.itemId }));
      entry.disabled = !node;
      box.append(entry);
    } else if (ref.kind === "file") {
      box.append(action("查看演变 · " + basename(ref.target), () => studio.go("history", node, { target: ref.target })),
        hint(ref.target));
    } else if (ref.kind === "link") {
      box.append(hint(ref.target));
      if (node) box.append(jump(node));
    } else if (node) box.append(origin(node, ref.kind));
    return box;
  }

  function ledger(root, selected, section, focus) {
    const decision = section === "decisions";
    const noun = decision ? "决策" : "结论";
    const items = records(section);
    const { active, replacements } = decisionState();
    const nodes = studio.nodes().filter(node => !node.turn.pending)
      .sort((a, b) => (b.turn.startedAtMs || 0) - (a.turn.startedAtMs || 0));
    const anchor = nodes.find(node => node.key === selected?.key) || nodes[0];
    if (anchor) nodes.unshift(...nodes.splice(nodes.indexOf(anchor), 1));
    if (anchor && anchor.key === selected?.key && (focus.itemId || focus.target)) {
      const ref = focus.itemId ? { kind: "tool", itemId: focus.itemId } : { kind: "file", target: focus.target };
      editor({ ...studio.ref(anchor), refs: [{ ...studio.ref(anchor), ...ref }] });
      return;
    }
    const stateOf = item => {
      if (decision) return replacements.has(item.id) ? "已替代" : item.status === "active" ? "生效中" : "已废弃";
      if (!item.refs?.length) return "待验证";
      return item.status === "confirmed" ? "人工确认" : item.status === "refuted" ? "人工否定" : "待验证";
    };
    const count = decision ? active.length + " 项生效" : items.filter(item => stateOf(item) === "待验证").length + " 项待验证";
    const tools = row(element("h3", "", decision ? "决策记录" : "结论与证据"), tag(count));
    if (anchor) tools.append(action("记录" + noun, () => editor(studio.ref(anchor)), "primary"));
    const notice = element("div", "st-muted");
    notice.setAttribute("role", "status");
    if (decision && active.length) tools.append(action("复制有效决策", async () => {
      const text = activeText();
      try {
        await navigator.clipboard.writeText(text);
        notice.textContent = "已复制 " + active.length + " 项有效决策，可粘贴到新分支。";
      } catch {
        const copy = textBox(text, "", text.length);
        copy.readOnly = true;
        notice.replaceChildren(field("请手动复制有效决策", copy));
        copy.select();
      }
    }));
    root.append(tools, hint(decision ? "候选来自已载入的问答。确认后才会生效，替代旧决策会保留变更历史。" :
      "回复中的结论只是候选。请对照工具结果、产物或消息，手动判断证据是否充分。"), notice);
    if (!anchor) root.append(hint("请先载入一轮对话再记录。"));
    const suggestions = candidates(nodes, decision, items);
    if (suggestions.length) {
      const list = block("trust-list");
      const candidateBox = fold("待确认候选 · " + suggestions.length, list);
      const more = action("更多候选", addSome);
      let index = 0;
      function addSome() {
        for (const item of suggestions.slice(index, index + 5)) {
          const node = source(item);
          if (!node) continue;
          list.append(block("trust-line", block("", element("p", "", item.title),
            hint((item.kind === "question" ? "用户提问" : "Codex 回复") + " · " + sourceName(node))),
            action("核对并记录", () => editor(item))));
        }
        index += 5;
        more.hidden = index >= suggestions.length;
      }
      addSome();
      candidateBox.append(more);
      candidateBox.open = !items.length;
      root.append(candidateBox);
    }
    if (!items.length) {
      root.append(element("p", "st-empty", "还没有保存的" + noun + "。可从上方手动记录或核对候选。"));
      return;
    }
    const at = item => source(item)?.turn.startedAtMs || item.originAt || item.createdAt;
    for (const item of items.slice().sort((a, b) => at(b) - at(a) || b.createdAt - a.createdAt)) {
      const node = source(item);
      const status = stateOf(item);
      const old = items.find(other => other.id === item.replaces);
      const next = replacements.get(item.id);
      const badge = tag(status);
      badge.dataset.state = next ? "superseded" : item.status;
      const body = block("st-panel trust-item", row(badge, hint(time(at(item)))),
        element("strong", "", item.title));
      if (item.note) body.append(element("p", "trust-note", item.note));
      if (old) body.append(hint("替代了“" + short(old.title) + "”"));
      if (next) body.append(hint("已由“" + short(next.title) + "”替代"));
      if (node) body.append(hint(sourceName(node)), origin(node, item.kind || (decision ? "question" : "answer")));
      if (item.refs?.length) {
        const refs = fold((decision ? "关联产物" : "证据记录") + " · " + item.refs.length, ...item.refs.map(showRef));
        refs.open = !decision;
        body.append(refs);
      } else if (!decision) body.append(hint("尚未关联证据"));
      const actions = row(jump(node), action("编辑", () => editor(item)));
      if (decision && active.includes(item) && anchor) {
        actions.append(action("用新决策替代", () => editor({ ...studio.ref(anchor), replaces: item.id })));
      }
      if (!next) {
        const del = action("删除", () => {
          const confirm = row(hint(old ? "删除后将恢复被替代的决策。" : "要删除这项记录吗？"),
            action("取消", () => confirm.replaceWith(del)),
            action("确认删除", async event => {
              event.currentTarget.disabled = true;
              const ok = await studio.save(section, studio.data[section].filter(other => other.id !== item.id));
              if (ok && root.isConnected) studio.go(section, anchor);
              else confirm.replaceWith(del);
            }, "danger"));
          del.replaceWith(confirm);
        });
        actions.append(del);
      }
      body.append(actions);
      root.append(body);
    }

    function editor(item) {
      const editing = Boolean(item.id);
      const previous = items.find(other => other.id === item.replaces);
      const sourceNode = source(item);
      const sourceKind = item.kind || (decision ? "question" : "answer");
      const refs = new Map();
      const refKey = ref => JSON.stringify([ref.threadId, ref.turnId, ref.kind, ref.itemId, ref.target]);
      for (const ref of item.refs || []) refs.set(refKey(ref), ref);
      const heading = row(element("h3", "", (editing ? "编辑" : "记录") + noun), action("返回", cancel));
      const title = textBox(item.title, decision ? "这次确定采用什么方案？" : "需要核对的具体结论", 600);
      const note = textBox(item.note, decision ? "为什么做出这个选择？" : "每项证据能说明什么？还缺哪些验证？", 1800);
      const status = decision ? choice([["active", "生效中"], ["retired", "已废弃"]], item.status || "active") :
        choice([["pending", "待验证"], ["confirmed", "人工确认"], ["refuted", "人工否定"]], item.status || "pending");
      const excerpt = block("trust-source");
      const list = block("trust-list");
      const lookup = block("trust-list");
      const panel = block("st-stack", heading);
      panel.append(hint(sourceNode ? sourceName(sourceNode) : "来源轮次未载入"));
      if (sourceNode) panel.append(origin(sourceNode, sourceKind, true));
      const replacement = decision && !editing && active.length ? choice(
        [["", "保留所有现有决策"], ...active.map(other => [other.id, short(other.title)])], previous?.id || "") : null;
      if (replacement) panel.append(field("要替代哪一项决策？", replacement));
      else if (previous) panel.append(hint("替代“" + previous.title + "”"));
      panel.append(field(noun, title), field(decision ? "原因与影响" : "核验说明", note));
      const turnOptions = nodes.map(node => [node.key, short(sourceName(node), 60) + " · " + short(turnTitle(node.turn), 42)]);
      const scope = choice(turnOptions, (sourceNode || anchor)?.key);
      if (anchor) {
        const picker = fold(decision ? "选择关联产物" : "选择证据", field("从已载入的轮次选择", scope), lookup);
        picker.open = !editing;
        panel.append(picker);
      }
      const message = element("p", "trust-message");
      message.setAttribute("role", "status");
      const save = action("保存" + noun, commit, "primary");
      const controls = row(save, action("取消", cancel));
      panel.append(excerpt, list);
      if (!replacements.has(item.id)) panel.append(field("状态", status));
      else panel.append(hint("此决策已被替代。"));
      panel.append(message, controls);
      root.replaceChildren(panel);
      panel.scrollIntoView({ block: "start", behavior: "instant" });
      title.focus({ preventScroll: true });
      function cancel() { studio.go(section, anchor); }
      function resetJudgment() {
        if (!decision && status.value !== "pending") {
          status.value = "pending";
          message.textContent = "结论或证据已改变，请重新核对。";
        }
      }
      title.addEventListener("input", resetJudgment);
      function redrawRefs() {
        const evidence = [...refs.values()];
        excerpt.textContent = (decision ? "关联产物" : "已选证据") + " · " + refs.size;
        list.replaceChildren();
        for (const ref of evidence) {
          const node = source(ref);
          const label = ref.kind === "tool" ? ref.label || "工具 · " + ref.itemId :
            ref.target || (ref.kind === "question" ? "用户提问" : "Codex 回复");
          list.append(block("trust-line", block("", element("p", "", label), hint(node ? sourceName(node) : "对应轮次未载入")),
            action("移除", () => {
              refs.delete(refKey(ref));
              resetJudgment();
              redrawRefs();
            })));
        }
        for (const button of lookup.querySelectorAll("[data-trust-key]")) {
          button.disabled = refs.has(button.dataset.trustKey);
          button.textContent = button.disabled ? "已选" : "选择";
        }
        if (!decision) {
          status.options[1].disabled = status.options[2].disabled = !refs.size;
          if (!refs.size) status.value = "pending";
        }
      }
      function offer(node, data, title, detail) {
        const ref = { ...studio.ref(node), ...data };
        const add = action("选择", () => {
          if (refs.size >= 16) {
            message.textContent = "每条记录最多关联 16 项。";
            return;
          }
          refs.set(refKey(ref), ref);
          resetJudgment();
          redrawRefs();
        });
        add.dataset.trustKey = refKey(ref);
        return block("trust-line", detail || element("span", "", title), add);
      }
      function loadLookup() {
        const node = nodes.find(node => node.key === scope.value);
        lookup.replaceChildren();
        if (!node) return;
        if (!decision) {
          if (node.turn.question) lookup.append(offer(node, { kind: "question" }, "", origin(node, "question", true)));
          if (node.turn.answer && node.key !== sourceNode?.key) {
            lookup.append(offer(node, { kind: "answer" }, "", origin(node, "answer", true)));
          }
          const box = block("trust-list trust-tool-list");
          const loader = action("载入工具记录", async () => {
            loader.disabled = true;
            loader.textContent = "正在读取工具记录…";
            try {
              const events = await studio.records(node);
              if (!box.isConnected) return;
              const tools = events.filter(event => event.kind === "tool" && event.tool?.id).map(event => event.tool);
              // 保存来源 ID 和工具类型，命令及返回结果仍按需从 Codex 读取。
              const rows = tools.map((tool, index) => offer(node, { kind: "tool", itemId: tool.id,
                label: "第 " + (index + 1) + " 次 · " + (tool.name || tool.type).split(" · ")[0] },
                "", makeToolEntry(tool, node.lane.thread.id, node.turn.id)));
              box.replaceChildren(...rows);
              if (!tools.length) box.append(hint("这轮没有可关联的工具记录。"));
              redrawRefs();
            } catch (error) {
              loader.disabled = false;
              loader.textContent = "重新载入工具记录";
              box.replaceChildren(hint(error.message || "未能读取工具记录。"), loader);
            }
          });
          box.append(loader);
          lookup.append(box);
        }
        for (const artifact of node.turn.artifacts || []) {
          lookup.append(offer(node, { kind: artifact.kind, target: artifact.target },
            (artifactOperations[artifact.operation] || "产物") + " · " + artifact.target));
        }
        if (decision && !node.turn.artifacts?.length) lookup.append(hint("该轮暂无已载入的产物，仍可直接保存决策。"));
        if (node.turn.artifactsOmitted) lookup.append(hint("部分产物未载入。"));
        redrawRefs();
      }
      scope.addEventListener("change", loadLookup);
      loadLookup();
      redrawRefs();
      async function commit() {
        if (!title.value.trim()) {
          message.textContent = "请填写" + noun + "。";
          title.focus();
          return;
        }
        if (!decision && status.value !== "pending" && !refs.size) {
          message.textContent = "请先关联证据，或保存为待验证。";
          return;
        }
        if (replacement?.value && status.value !== "active") {
          message.textContent = "新决策需生效后才能替代旧决策。";
          return;
        }
        const entry = { id: item.id || requestKey(), title: title.value.trim(), note: note.value.trim(),
          threadId: item.threadId, turnId: item.turnId, kind: sourceKind, status: status.value,
          refs: [...refs.values()], createdAt: item.createdAt || Date.now(),
          originAt: sourceNode?.turn.startedAtMs || item.originAt || null };
        if (editing && previous) entry.replaces = previous.id;
        else if (replacement?.value) entry.replaces = replacement.value;
        const updated = editing ? studio.data[section].map(other => other.id === item.id ? entry : other)
          : [...studio.data[section], entry];
        save.disabled = true;
        const ok = await studio.save(section, updated);
        if (ok && panel.isConnected) studio.go(section, anchor);
        else save.disabled = false;
      }
    }
  }


  // 与会话产物共用仓库归组规则。不能确定仓库时保留绝对路径，避免仅按文件名误合并。
  async function groups(paths) {
    const metadata = new Map();
    let partial = false;
    if (host?.capabilities.serverTools) {
      for (let offset = 0; offset < paths.length; offset += 200) {
        try {
          const result = await callTool("conversation_map_artifact_groups", { paths: paths.slice(offset, offset + 200) }, 25000);
          for (const group of result.groups) metadata.set(group.target, group);
        } catch { partial = true; }
      }
    }
    return { metadata, partial };
  }
  function identity(artifact, location) {
    return JSON.stringify(location?.repository && location.relativePath
      ? [artifact.kind, location.repository.key, location.relativePath] : [artifact.kind, artifact.target]);
  }
  function evolutionEntry({ node, artifact }, expanded) {
    const { target, operation, lines } = artifact;
    const label = artifactOperations[operation] || "产物";
    const body = block("st-stack trust-version", hint(target));
    if (lines?.length) body.append(hint("提及第 " + lines.join("、") + " 行"));
    const heading = sourceName(node) + " · " + short(turnTitle(node.turn), 64);
    const entry = fold(heading, body);
    const summary = entry.querySelector("summary");
    summary.prepend(tag(label), document.createTextNode(" " + time(node.turn.startedAtMs) + "　"));
    const files = block("trust-list");
    body.append(row(jump(node), action("本轮回放", () => studio.go("replay", node)),
      action("用作证据", () => studio.go("evidence", node, { target }))),
      origin(node, "question"), origin(node, "answer"), files);
    if (operation === "linked") files.append(hint("回复中提及该文件，未记录此轮对它的修改。"));
    else files.append(action("查看文件差异", load));
    async function load() {
      files.replaceChildren(hint("正在查找本轮文件变更…"));
      try {
        const events = await studio.records(node);
        if (!files.isConnected) return;
        const tools = events.map(event => event.tool).filter(tool => tool?.type === "fileChange");
        const exact = tools.filter(tool => tool.changedPaths?.includes(target));
        files.replaceChildren();
        if (exact.length) {
          files.append(hint("与此路径匹配的变更 · " + exact.length + " 次。同一次操作可能还包含其他文件。"));
          exact.forEach((tool, index) => {
            const detail = makeToolEntry(tool, node.lane.thread.id, node.turn.id);
            files.append(detail);
            if (!index) detail.open = true;
          });
        } else {
          files.append(hint("未找到路径完全匹配的文件差异。"));
          if (tools.length) files.append(fold("查看本轮全部文件变更 · " + tools.length,
            ...tools.map(tool => makeToolEntry(tool, node.lane.thread.id, node.turn.id))));
        }
      } catch (error) {
        files.replaceChildren(hint(error.message || "无法读取文件变更。"), action("重试", load));
      }
    }
    entry.open = expanded;
    return entry;
  }

  async function history(root, selected, focus) {
    const all = [];
    const title = element("h3", "", "产物时间机器");
    const status = hint("正在按仓库和应用整理文件…");
    root.append(title, status);
    let partial = [...lanes.values()].some(lane => lane.thread.olderOmitted || lane.thread.summaryOnly);
    for (const node of studio.nodes()) {
      partial ||= node.turn.artifactsOmitted;
      for (const item of node.turn.artifacts || []) {
        if (item.kind !== "file") continue;
        const target = item.operation === "linked" && !item.lines
          ? item.target.replace(/(?::\d{1,8}(?::\d{1,8})?|#L\d{1,8})$/, "") : item.target;
        all.push({ node, artifact: { ...item, target } });
      }
    }
    if (!all.length) {
      status.textContent = "已载入的记录中暂无文件。可在地图中载入更早轮次后再查看。";
      return;
    }
    const { metadata, partial: failed } = await groups([...new Set(all.map(record => record.artifact.target))]);
    if (!root.isConnected) return;
    const files = new Map();
    const byTime = record => record.node.turn.startedAtMs || 0;
    all.sort((a, b) => byTime(a) - byTime(b));
    let current;
    for (const record of all) {
      const { artifact, node } = record;
      const location = metadata.get(artifact.target);
      const key = identity(artifact, location);
      if (!files.has(key)) {
        const group = [location?.repository?.name, location?.application?.name].filter(Boolean).join(" / ");
        files.set(key, { title: basename(artifact.target), path: location?.relativePath || artifact.target,
          group: group || "未识别仓库", entries: [] });
      }
      const file = files.get(key);
      file.entries.push(record);
      if (focus.target ? artifact.target === focus.target : !current && node.key === selected?.key) current = file;
    }
    const sorted = [...files.values()].sort((a, b) => byTime(b.entries.at(-1)) - byTime(a.entries.at(-1)));
    status.textContent = "已载入 " + sorted.length + " 个文件，按轮次时间从早到晚排列。"
      + (partial ? "部分轮次或产物未载入。" : "") + (failed ? "部分路径暂时无法归组。" : "");
    const missingTarget = focus.target && !current;
    if (missingTarget) root.append(hint("未找到指定文件的记录 · " + focus.target));
    const search = element("input", "");
    search.type = "search";
    search.placeholder = "搜索文件名、路径或应用";
    search.setAttribute("aria-label", search.placeholder);
    const options = block("trust-filelist");
    const timeline = block("st-stack trust-timeline");
    root.append(block("trust-columns", block("trust-browser", search, options), timeline));
    function selectFile(file) {
      current = file;
      timeline.replaceChildren();
      if (!file) {
        timeline.append(element("p", "st-empty", options.childElementCount ? "请选择一个已载入的文件。" : "没有匹配的文件。"));
        return;
      }
      const changes = file.entries.filter(record => record.artifact.operation !== "linked");
      timeline.append(row(element("strong", "", file.title), tag("变更 " + changes.length + " 轮"),
        tag("提及 " + (file.entries.length - changes.length) + " 轮")), hint(file.group + " · " + file.path));
      const preferred = file.entries.find(record => record.node.key === selected?.key) || changes.at(-1) || file.entries.at(-1);
      for (const record of file.entries) timeline.append(evolutionEntry(record, record === preferred));
      for (const button of options.children) button.setAttribute("aria-pressed", String(button === file.button));
    }
    function filter() {
      const input = search.value.trim().toLowerCase();
      const matches = sorted.filter(file => [file.path, file.group, ...file.entries.map(record => record.artifact.target)]
        .some(text => text.toLowerCase().includes(input)));
      options.replaceChildren();
      for (const file of matches) {
        const button = action("", () => selectFile(file));
        button.append(element("strong", "", file.title + " · " + file.entries.length), hint(file.group + " · " + file.path));
        file.button = button;
        options.append(button);
      }
      const initial = matches.includes(current) ? current : missingTarget && !input ? undefined : matches[0];
      selectFile(initial);
      if (initial && initial.button.offsetTop > options.clientHeight - initial.button.offsetHeight) {
        options.scrollTop = Math.max(0, initial.button.offsetTop - options.clientHeight / 2);
      }
    }
    search.addEventListener("input", filter);
    filter();
  }
  function render(root, node, section, focus = {}) {
    root.classList.add("st-stack", "trust-root");
    if (section === "history") return history(root, node, focus);
    ledger(root, node, section, focus);
  }
  return { render, activeText, groups, identity };
})();
