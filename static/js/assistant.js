(function () {
    const root = document.getElementById("eveCompanionRoot");
    const win = document.getElementById("eveAssistantWindow");
    const launcher = document.getElementById("eveMascotLauncher");
    const peeker = document.getElementById("eveChatPeeker");
    const notifDot = document.getElementById("eveMascotNotifDot");
    const openBtns = document.querySelectorAll(".eve-assistant-open-trigger");
    const minimizeBtn = document.getElementById("eveAssistantMinimizeBtn");
    const closeBtn = document.getElementById("eveAssistantCloseBtn");
    const resetBtn = document.getElementById("eveAssistantResetBtn");
    const messagesEl = document.getElementById("eveAssistantMessages");
    const emptyEl = document.getElementById("eveAssistantEmpty");
    const promptsEl = document.getElementById("eveAssistantPrompts");
    const errorEl = document.getElementById("eveAssistantError");
    const form = document.getElementById("eveAssistantForm");
    const input = document.getElementById("eveAssistantInput");
    const sendBtn = document.getElementById("eveAssistantSendBtn");
    const miniAvatarTpl = document.getElementById("eveMiniAvatarTemplate");

    if (!root || !win || !form || !input) return;

    const HISTORY_URL = root.dataset.historyUrl;
    const CHAT_URL = root.dataset.chatUrl;
    const RESET_URL = root.dataset.resetUrl;
    const STORAGE_OPEN_KEY = "eve_assistant_open";

    let conversationId = null;
    let historyLoaded = false;
    let isBusy = false;
    let expressionTimer = null;
    let baseExpression = "idle";

    function getCsrfToken() {
        const el = document.querySelector('input[name="csrfmiddlewaretoken"]');
        if (el && el.value) return el.value;
        const match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
        return match ? decodeURIComponent(match[1]) : "";
    }

    function setExpression(state, revertAfterMs) {
        if (expressionTimer) {
            clearTimeout(expressionTimer);
            expressionTimer = null;
        }
        if (launcher) launcher.setAttribute("data-expression", state);
        if (peeker) peeker.setAttribute("data-expression", state);

        if (revertAfterMs) {
            expressionTimer = setTimeout(function () {
                if (!isBusy) {
                    setExpression(baseExpression);
                }
            }, revertAfterMs);
        }
    }

    function setNotification(active) {
        if (!notifDot) return;
        notifDot.classList.toggle("d-none", !active);
        if (active) {
            baseExpression = "notification";
            setExpression("notification");
        } else {
            baseExpression = "idle";
            if (!isBusy) setExpression("idle");
        }
    }

    function escapeHtml(str) {
        return String(str || "")
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#39;");
    }

    function formatSimpleMarkdown(text) {
        return escapeHtml(text)
            .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
            .replace(/`([^`]+)`/g, "<code>$1</code>")
            .replace(/\n/g, "<br>");
    }

    function showError(msg) {
        if (!errorEl) return;
        if (!msg) {
            errorEl.classList.add("d-none");
            errorEl.textContent = "";
        } else {
            errorEl.textContent = msg;
            errorEl.classList.remove("d-none");
        }
    }

    function autoResizeTextarea() {
        input.style.height = "auto";
        input.style.height = Math.min(input.scrollHeight, 92) + "px";
    }

    function renderPrompts(prompts) {
        if (!promptsEl) return;
        promptsEl.innerHTML = "";
        (prompts || []).forEach(function (promptText) {
            const btn = document.createElement("button");
            btn.type = "button";
            btn.className = "eve-chat-prompt-chip";
            btn.textContent = promptText;
            btn.addEventListener("click", function () {
                sendMessage(promptText);
            });
            promptsEl.appendChild(btn);
        });
    }

    function createMiniAvatarNode(expr) {
        if (miniAvatarTpl && miniAvatarTpl.content) {
            const clone = miniAvatarTpl.content.cloneNode(true);
            const av = clone.querySelector(".eve-chat-mini-avatar");
            if (av && expr) av.setAttribute("data-expression", expr);
            return clone;
        }
        return null;
    }

    function appendMessage(msg) {
        const isUser = msg.role === "USER";
        const row = document.createElement("div");
        row.className =
            "eve-chat-row " +
            (isUser ? "is-user" : "is-assistant") +
            (msg.permission_denied ? " is-restricted" : "");

        if (!isUser) {
            const avNode = createMiniAvatarNode(msg.permission_denied ? "error" : "idle");
            if (avNode) row.appendChild(avNode);
        }

        const col = document.createElement("div");
        col.className = "eve-chat-msg-col";

        const bubble = document.createElement("div");
        bubble.className = "eve-chat-bubble";
        bubble.innerHTML = formatSimpleMarkdown(msg.content || msg.reply || "");
        col.appendChild(bubble);

        if (Array.isArray(msg.items) && msg.items.length > 0) {
            const list = document.createElement("div");
            list.className = "eve-chat-cards";
            msg.items.forEach(function (item) {
                const card = document.createElement(item.url ? "a" : "div");
                card.className = "eve-chat-card";
                if (item.url) card.href = item.url;
                card.innerHTML =
                    '<div class="eve-chat-card-title">' + escapeHtml(item.title) + "</div>" +
                    (item.subtitle ? '<div class="eve-chat-card-sub">' + escapeHtml(item.subtitle) + "</div>" : "") +
                    (item.meta ? '<div class="eve-chat-card-meta">' + escapeHtml(item.meta) + "</div>" : "");
                list.appendChild(card);
            });
            col.appendChild(list);
        }

        if (msg.proposal && msg.proposal.id && msg.proposal.respond_url) {
            const prop = msg.proposal;
            const p = prop.payload || {};
            const box = document.createElement("div");
            box.className = "eve-chat-proposal";

            let fieldsHtml = "";
            if (Array.isArray(prop.preview_fields) && prop.preview_fields.length > 0) {
                fieldsHtml = prop.preview_fields
                    .map(function (f) {
                        return "<div><strong>" + escapeHtml(f.label) + ":</strong> " + escapeHtml(f.value) + "</div>";
                    })
                    .join("");
            } else {
                const datesList = Array.isArray(p.dates) ? p.dates.join(", ") : "";
                fieldsHtml =
                    "<div><strong>Title:</strong> " + escapeHtml(p.title || "") + "</div>" +
                    "<div><strong>Organization:</strong> " + escapeHtml(p.company_name || "") + "</div>" +
                    "<div><strong>Date(s):</strong> " + escapeHtml(datesList) + "</div>" +
                    "<div><strong>Time:</strong> " + escapeHtml((p.start_time || "") + " – " + (p.end_time || "")) + "</div>" +
                    "<div><strong>Venue:</strong> " + escapeHtml(p.location || "TBD") + "</div>" +
                    "<div><strong>Required Staff:</strong> " + escapeHtml(String(p.required_staff || 1)) + "</div>";
            }

            box.innerHTML =
                '<div class="eve-chat-proposal-title">' + escapeHtml(prop.title || "Action Preview") + "</div>" +
                '<div class="eve-chat-proposal-grid">' + fieldsHtml + "</div>";

            if (prop.status === "PENDING") {
                const btnRow = document.createElement("div");
                btnRow.className = "eve-chat-proposal-btns";

                const confirmBtn = document.createElement("button");
                confirmBtn.type = "button";
                confirmBtn.className = "eve-btn eve-btn-primary eve-btn-sm";
                confirmBtn.textContent = prop.confirm_label || "Confirm & Create";

                const cancelBtn = document.createElement("button");
                cancelBtn.type = "button";
                cancelBtn.className = "eve-btn eve-btn-secondary eve-btn-sm";
                cancelBtn.textContent = "Cancel";

                async function handleDecision(decision) {
                    confirmBtn.disabled = true;
                    cancelBtn.disabled = true;
                    setExpression("thinking");
                    try {
                        const r = await fetch(prop.respond_url, {
                            method: "POST",
                            headers: {
                                "Content-Type": "application/json",
                                "X-CSRFToken": getCsrfToken(),
                                "X-Requested-With": "XMLHttpRequest",
                            },
                            body: JSON.stringify({ decision: decision }),
                        });
                        const resData = await r.json();
                        if (!r.ok) {
                            setExpression("error", 3000);
                            showError(resData.error || "Could not process action.");
                        } else {
                            btnRow.innerHTML =
                                '<span class="eve-chat-proposal-status">' +
                                (resData.status === "EXECUTED" ? "Confirmed" : "Cancelled") +
                                "</span>";
                            appendMessage({
                                role: "ASSISTANT",
                                content: resData.reply,
                                actions: resData.actions || [],
                                created_at: new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }),
                            });
                            setExpression("responding", 2200);
                        }
                    } catch (err) {
                        setExpression("error", 3000);
                        showError("Network error while confirming action.");
                    }
                }

                confirmBtn.addEventListener("click", function () { handleDecision("confirm"); });
                cancelBtn.addEventListener("click", function () { handleDecision("cancel"); });

                btnRow.appendChild(confirmBtn);
                btnRow.appendChild(cancelBtn);
                box.appendChild(btnRow);
            } else {
                const st = document.createElement("div");
                st.className = "eve-chat-proposal-status";
                st.textContent = prop.status;
                box.appendChild(st);
            }
            col.appendChild(box);
        }

        if (Array.isArray(msg.actions) && msg.actions.length > 0) {
            const actionsRow = document.createElement("div");
            actionsRow.className = "eve-chat-actions";
            msg.actions.forEach(function (act) {
                if (!act.url) return;
                const a = document.createElement("a");
                a.href = act.url;
                a.className = "eve-btn eve-btn-secondary eve-btn-sm";
                a.textContent = act.label || "Open";
                actionsRow.appendChild(a);
            });
            col.appendChild(actionsRow);
        }

        if (msg.created_at) {
            const ts = document.createElement("div");
            ts.className = "eve-chat-time";
            ts.textContent = msg.created_at;
            col.appendChild(ts);
        }

        row.appendChild(col);
        messagesEl.appendChild(row);
        messagesEl.scrollTop = messagesEl.scrollHeight;
    }

    function appendThinkingIndicator() {
        const row = document.createElement("div");
        row.className = "eve-chat-row is-assistant";
        row.id = "eveAssistantLoading";

        const avNode = createMiniAvatarNode("thinking");
        if (avNode) row.appendChild(avNode);

        const col = document.createElement("div");
        col.className = "eve-chat-msg-col";
        col.innerHTML =
            '<div class="eve-chat-bubble eve-chat-thinking">' +
            '<span>Eve is thinking</span>' +
            '<span class="eve-chat-dots" aria-hidden="true"><span></span><span></span><span></span></span>' +
            "</div>";
        row.appendChild(col);
        messagesEl.appendChild(row);
        messagesEl.scrollTop = messagesEl.scrollHeight;
    }

    function removeThinkingIndicator() {
        const loader = document.getElementById("eveAssistantLoading");
        if (loader) loader.remove();
    }

    function clearThread() {
        messagesEl.querySelectorAll(".eve-chat-row:not(.eve-chat-welcome .eve-chat-row)").forEach(function (el) {
            el.remove();
        });
        if (promptsEl) promptsEl.classList.remove("d-none");
    }

    async function loadHistory() {
        if (historyLoaded) return;
        showError("");
        try {
            const resp = await fetch(HISTORY_URL, {
                headers: { "X-Requested-With": "XMLHttpRequest" },
            });
            if (!resp.ok) throw new Error("Unable to load conversation history.");
            const data = await resp.json();
            conversationId = data.conversation_id;
            const subtitleEl = document.querySelector(".eve-chat-subtitle");
            if (subtitleEl && data.user_role) {
                subtitleEl.textContent = "Your AI Assistant · " + data.user_role;
            }
            renderPrompts(data.starter_prompts || []);
            clearThread();
            if (Array.isArray(data.messages) && data.messages.length > 0) {
                if (promptsEl) promptsEl.classList.add("d-none");
                data.messages.forEach(appendMessage);
            }
            historyLoaded = true;
        } catch (err) {
            setExpression("error", 3500);
            showError(err.message || "Could not load conversation.");
        }
    }

    async function sendMessage(text) {
        const clean = (text || "").trim();
        if (!clean || isBusy) return;

        isBusy = true;
        showError("");
        input.value = "";
        autoResizeTextarea();
        input.disabled = true;
        sendBtn.disabled = true;
        if (promptsEl) promptsEl.classList.add("d-none");

        const nowLabel = new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
        appendMessage({ role: "USER", content: clean, created_at: nowLabel });
        setExpression("thinking");
        appendThinkingIndicator();

        try {
            const resp = await fetch(CHAT_URL, {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRFToken": getCsrfToken(),
                    "X-Requested-With": "XMLHttpRequest",
                },
                body: JSON.stringify({
                    message: clean,
                    conversation_id: conversationId,
                }),
            });
            const data = await resp.json();
            removeThinkingIndicator();

            if (!resp.ok) {
                setExpression("error", 3500);
                showError(data.error || "Eve could not process that request.");
            } else {
                conversationId = data.conversation_id;
                const replyTime = new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
                appendMessage({
                    role: "ASSISTANT",
                    content: data.reply,
                    permission_denied: data.permission_denied,
                    items: data.items,
                    actions: data.actions,
                    proposal: data.proposal,
                    created_at: replyTime,
                });

                if (!win.classList.contains("is-open")) {
                    setNotification(true);
                } else if (data.permission_denied) {
                    setExpression("error", 2800);
                } else {
                    setExpression("responding", 2400);
                }
            }
        } catch (err) {
            removeThinkingIndicator();
            setExpression("error", 3500);
            showError("Connection issue while reaching Eve. Please try again.");
        } finally {
            isBusy = false;
            input.disabled = false;
            sendBtn.disabled = false;
            if (win.classList.contains("is-open")) {
                input.focus();
            }
        }
    }

    function openWindow(skipFocus) {
        win.classList.add("is-open");
        win.setAttribute("aria-hidden", "false");
        root.classList.add("is-open");
        if (launcher) launcher.setAttribute("aria-expanded", "true");
        setNotification(false);
        setExpression("responding", 1200);
        try {
            sessionStorage.setItem(STORAGE_OPEN_KEY, "1");
        } catch (e) {}
        loadHistory();
        if (!skipFocus) {
            setTimeout(function () {
                input.focus();
            }, 140);
        }
    }

    function closeWindow() {
        win.classList.remove("is-open");
        win.setAttribute("aria-hidden", "true");
        root.classList.remove("is-open");
        if (launcher) launcher.setAttribute("aria-expanded", "false");
        try {
            sessionStorage.setItem(STORAGE_OPEN_KEY, "0");
        } catch (e) {}
    }

    openBtns.forEach(function (btn) {
        btn.addEventListener("click", function () {
            if (win.classList.contains("is-open")) {
                closeWindow();
            } else {
                openWindow(false);
            }
        });
    });

    if (launcher) {
        launcher.addEventListener("mouseenter", function () {
            if (!isBusy && baseExpression === "idle") {
                setExpression("hover");
            }
        });
        launcher.addEventListener("mouseleave", function () {
            if (!isBusy) {
                setExpression(baseExpression);
            }
        });
    }

    if (minimizeBtn) minimizeBtn.addEventListener("click", closeWindow);
    if (closeBtn) closeBtn.addEventListener("click", closeWindow);

    document.addEventListener("keydown", function (e) {
        if (e.key === "Escape" && win.classList.contains("is-open")) {
            closeWindow();
            if (launcher) launcher.focus();
        }
    });

    if (resetBtn) {
        resetBtn.addEventListener("click", async function () {
            if (isBusy) return;
            showError("");
            try {
                const resp = await fetch(RESET_URL, {
                    method: "POST",
                    headers: {
                        "X-CSRFToken": getCsrfToken(),
                        "X-Requested-With": "XMLHttpRequest",
                    },
                });
                const data = await resp.json();
                if (resp.ok) {
                    conversationId = data.conversation_id;
                    clearThread();
                    renderPrompts(data.starter_prompts || []);
                    setExpression("responding", 1200);
                }
            } catch (err) {
                setExpression("error", 3000);
                showError("Could not start a new conversation.");
            }
        });
    }

    input.addEventListener("input", autoResizeTextarea);

    input.addEventListener("keydown", function (e) {
        if (e.key === "Enter" && !e.shiftKey) {
            e.preventDefault();
            sendMessage(input.value);
        }
    });

    form.addEventListener("submit", function (e) {
        e.preventDefault();
        sendMessage(input.value);
    });

    // Restore open state seamlessly across page navigations
    try {
        if (sessionStorage.getItem(STORAGE_OPEN_KEY) === "1") {
            openWindow(true);
        }
    } catch (e) {}
})();
