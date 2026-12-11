(function () {
  "use strict";

  let bridge = null;
  let dragAnchor = null;

  const el = (id) => document.getElementById(id);

  function escapeHtml(raw) {
    return String(raw || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function renderMarkdownSafe(rawMd) {
    const escaped = escapeHtml(rawMd);
    const codeBlocks = [];
    let text = escaped.replace(/```([\s\S]*?)```/g, function (_m, code) {
      const idx = codeBlocks.length;
      codeBlocks.push("<pre><code>" + code.trim() + "</code></pre>");
      return "\x00CODEBLOCK_" + idx + "\x00";
    });

    text = text.replace(/`([^`]+)`/g, "<code>$1</code>");
    text = text.replace(/^### (.+)$/gm, "<h3>$1</h3>");
    text = text.replace(/^## (.+)$/gm, "<h2>$1</h2>");
    text = text.replace(/^# (.+)$/gm, "<h1>$1</h1>");
    text = text.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    text = text.replace(/\*([^*]+)\*/g, "<em>$1</em>");
    text = text.replace(/^[-*] (.+)$/gm, "• $1");
    text = text.replace(/\n/g, "<br>");

    text = text.replace(/\x00CODEBLOCK_(\d+)\x00/g, function (_m, idx) {
      return codeBlocks[Number(idx)] || "";
    });
    return text;
  }

  function appendCard(kind, titleOrRaw, metaLabel, rawForCopy) {
    const feed = el("chat-feed");
    const card = document.createElement("div");
    card.className = "msg-card " + kind;

    const body = document.createElement("div");
    body.className = "msg-body";
    body.innerHTML = renderMarkdownSafe(titleOrRaw);
    card.appendChild(body);

    if (metaLabel || rawForCopy !== undefined) {
      const meta = document.createElement("div");
      meta.className = "msg-meta";
      const labelSpan = document.createElement("span");
      labelSpan.textContent = metaLabel || "";
      meta.appendChild(labelSpan);

      if (rawForCopy) {
        const actions = document.createElement("div");
        actions.className = "msg-actions";

        const copyBtn = document.createElement("button");
        copyBtn.className = "small-btn";
        copyBtn.textContent = "Copy";
        copyBtn.addEventListener("click", function () {
          if (bridge) {
            bridge.copy_text(rawForCopy);
          }
        });

        const exportBtn = document.createElement("button");
        exportBtn.className = "small-btn";
        exportBtn.textContent = "Export";
        exportBtn.addEventListener("click", function () {
          if (bridge) {
            bridge.export_markdown(rawForCopy);
          }
        });

        actions.appendChild(copyBtn);
        actions.appendChild(exportBtn);
        meta.appendChild(actions);
      }
      card.appendChild(meta);
    }

    feed.appendChild(card);
    feed.scrollTop = feed.scrollHeight;
  }

  function setBusy(busy, label) {
    el("send-btn").disabled = busy;
    el("summarize-chip").disabled = busy;
    el("eli5-chip").disabled = busy;
    if (busy) {
      el("loading-text").textContent = "⏳ Running via " + (label || "backend") + "...";
      el("loading-card").classList.remove("hidden");
      el("status-bar").textContent = "Running via " + (label || "backend") + "...";
    } else {
      el("loading-card").classList.add("hidden");
    }
  }

  function submitPrompt() {
    const input = el("prompt-input");
    const prompt = input.value.trim();
    if (!prompt || !bridge) {
      return;
    }
    appendCard("user", prompt, "You");
    input.value = "";
    bridge.ask_or_plan(prompt, el("autorun-toggle").checked);
  }

  function triggerSummary(presetOverride) {
    if (!bridge) {
      return;
    }
    const preset = presetOverride || el("preset-select").value;
    const customInstr = el("prompt-input").value.trim();
    bridge.summarize(preset, customInstr);
  }

  function initHeaderDrag() {
    const header = el("drawer-header");
    header.addEventListener("mousedown", function (e) {
      if (e.target.closest("button")) {
        return;
      }
      dragAnchor = { x: e.screenX, y: e.screenY };
    });
    window.addEventListener("mousemove", function (e) {
      if (!dragAnchor || !bridge) {
        return;
      }
      const dx = e.screenX - dragAnchor.x;
      const dy = e.screenY - dragAnchor.y;
      dragAnchor = { x: e.screenX, y: e.screenY };
      bridge.drag_by(dx, dy);
    });
    window.addEventListener("mouseup", function () {
      dragAnchor = null;
    });
  }

  function wireDomEvents() {
    initHeaderDrag();

    el("settings-btn").addEventListener("click", function () {
      el("settings-popover").classList.toggle("hidden");
    });
    el("collapse-btn").addEventListener("click", function () {
      if (bridge) {
        bridge.minimize();
      }
    });
    el("backend-select").addEventListener("change", function () {
      if (bridge) {
        bridge.set_backend(el("backend-select").value);
      }
    });
    el("refresh-backends-btn").addEventListener("click", function () {
      if (bridge) {
        bridge.refresh_backends();
      }
    });
    el("private-toggle").addEventListener("change", function () {
      if (bridge) {
        bridge.set_private_mode(el("private-toggle").checked);
      }
    });
    el("read-window-btn").addEventListener("click", function () {
      if (bridge) {
        bridge.read_active_window();
      }
    });
    el("preview-payload-btn").addEventListener("click", function () {
      if (bridge) {
        bridge.preview_payload();
      }
    });
    el("save-template-btn").addEventListener("click", function () {
      if (bridge) {
        bridge.save_template(el("prompt-input").value.trim());
      }
    });
    el("close-modal-btn").addEventListener("click", function () {
      el("payload-modal").classList.add("hidden");
    });

    el("summarize-chip").addEventListener("click", function () {
      triggerSummary(null);
    });
    el("eli5-chip").addEventListener("click", function () {
      triggerSummary("eli5");
    });
    el("send-btn").addEventListener("click", submitPrompt);
    el("prompt-input").addEventListener("keydown", function (e) {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        submitPrompt();
      }
    });
    el("stop-btn").addEventListener("click", function () {
      if (bridge) {
        bridge.stop_request();
      }
    });
    el("run-action-btn").addEventListener("click", function () {
      if (bridge) {
        bridge.run_action();
      }
    });
    el("cancel-action-btn").addEventListener("click", function () {
      if (bridge) {
        bridge.cancel_action();
      }
    });
  }

  function connectBridge(b) {
    bridge = b;

    b.privacyUpdated.connect(function (tierKey, badgeText) {
      const pill = el("privacy-pill");
      pill.textContent = badgeText;
      pill.className = "privacy-pill " + tierKey;
    });

    b.targetUpdated.connect(function (title, processName, statusText) {
      const chip = el("target-chip");
      chip.textContent = "Target: " + (processName || "Unknown");
      chip.title = title || "";
      el("status-bar").textContent = statusText || "Ready";
    });

    b.statusUpdated.connect(function (text) {
      el("status-bar").textContent = text;
    });

    b.busyChanged.connect(function (busy, label) {
      setBusy(busy, label);
    });

    b.responseReceived.connect(function (markdown, backendLabel) {
      appendCard("assistant", markdown, backendLabel, markdown);
      el("status-bar").textContent = "Done (" + backendLabel + ")";
    });

    b.errorReceived.connect(function (errMsg) {
      appendCard("error", "### ⚠️ Error\n\n`" + errMsg + "`", "Error");
      el("status-bar").textContent = "Error: " + errMsg.slice(0, 70);
    });

    b.backendsUpdated.connect(function (itemsJson, selectedValue) {
      const select = el("backend-select");
      const items = JSON.parse(itemsJson || "[]");
      select.innerHTML = "";
      items.forEach(function (item) {
        const opt = document.createElement("option");
        opt.value = item.value;
        opt.textContent = item.label;
        select.appendChild(opt);
      });
      if (selectedValue) {
        select.value = selectedValue;
      }
    });

    b.templatesUpdated.connect(function (templatesJson) {
      const select = el("preset-select");
      Array.from(select.options).forEach(function (opt) {
        if (opt.value.startsWith("saved:")) {
          opt.remove();
        }
      });
      const list = JSON.parse(templatesJson || "[]");
      list.forEach(function (tpl) {
        const opt = document.createElement("option");
        opt.value = "saved:" + tpl.instruction;
        opt.textContent = "Template: " + tpl.name;
        select.appendChild(opt);
      });
    });

    b.actionPlanProposed.connect(function (planJson) {
      const plan = JSON.parse(planJson);
      el("action-summary").textContent = plan.summary || "";
      const risk = el("high-risk-badge");
      if (plan.is_high_risk) {
        risk.classList.remove("hidden");
        risk.textContent = "⚠️ High Risk (" + (plan.high_risk_reasons || []).join(", ") + ")";
      } else {
        risk.classList.add("hidden");
      }
      const ul = el("action-steps");
      ul.innerHTML = "";
      (plan.steps || []).forEach(function (s, idx) {
        const li = document.createElement("li");
        li.textContent = (idx + 1) + ". " + s.action + "(" + s.el_id + ") — " + (s.reason || "");
        ul.appendChild(li);
      });
      el("action-card").classList.remove("hidden");
    });

    b.actionCleared.connect(function () {
      el("action-card").classList.add("hidden");
    });

    b.payloadPreviewReady.connect(function (title, bodyText) {
      el("payload-modal-title").textContent = title;
      el("payload-modal-body").textContent = bodyText;
      el("payload-modal").classList.remove("hidden");
    });

    b.privateModeSynced.connect(function (checked) {
      el("private-toggle").checked = Boolean(checked);
    });

    b.sync_initial_state();
  }

  document.addEventListener("DOMContentLoaded", function () {
    wireDomEvents();
    if (typeof QWebChannel !== "undefined" && typeof qt !== "undefined" && qt.webChannelTransport) {
      new QWebChannel(qt.webChannelTransport, function (channel) {
        connectBridge(channel.objects.copilotBridge);
      });
    }
  });
})();
