(function () {
    const drawer = document.getElementById("eveAssistantDrawer");
    const backdrop = document.getElementById("eveAssistantBackdrop");
    const openBtns = document.querySelectorAll(".eve-assistant-open-trigger");
    const closeBtn = document.getElementById("eveAssistantCloseBtn");
    const resetBtn = document.getElementById("eveAssistantResetBtn");
    const messagesEl = document.getElementById("eveAssistantMessages");
    const emptyEl = document.getElementById("eveAssistantEmpty");
    const promptsEl = document.getElementById("eveAssistantPrompts");
    const errorEl = document.getElementById("eveAssistantError");
    const form = document.getElementById("eveAssistantForm");
    const input = document.getElementById("eveAssistantInput");
    const sendBtn = document.getElementById("eveAssistantSendBtn");

    if (!drawer || !form || !input) return;

    const HISTORY_URL = drawer.dataset.historyUrl;
    const CHAT_URL = drawer.dataset.chatUrl;
    const RESET_URL = drawer.dataset.resetUrl;

    let conversationId = null;
    let historyLoaded = false;
    let isBusy = false;

    function getCsrfToken() {
        const el = document.querySelector('input[name="csrfmiddlewaretoken"]');
        if (el && el.value) return el.value;
        const match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
        return match ? decodeURIComponent(match[1]) : "";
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

    function renderPrompts(prompts) {
        if (!promptsEl) return;
        promptsEl.innerHTML = "";
        (prompts || []).forEach(function (promptText) {
            const btn = document.createElement("button");
            btn.type = "button";
            btn.className = "eve-assistant-prompt-chip";
            btn.textContent = promptText;
            btn.addEventListener("click", function () {
                sendMessage(promptText);
            });
            promptsEl.appendChild(btn);
        });
    }

    function appendMessage(msg) {
        if (emptyEl) emptyEl.classList.add("d-none");

        const wrapper = document.createElement("div");
        wrapper.className =
            "eve-assistant-msg " +
            (msg.role === "USER" ? "is-user" : "is-assistant") +
            (msg.permission_denied ? " is-restricted" : "");

        const bubble = document.createElement("div");
        bubble.className = "eve-assistant-bubble";
        bubble.innerHTML = formatSimpleMarkdown(msg.content || msg.reply || "");
        wrapper.appendChild(bubble);

        if (Array.isArray(msg.items) && msg.items.length > 0) {
            const list = document.createElement("div");
            list.className = "eve-assistant-cards";
            msg.items.forEach(function (item) {
                const card = document.createElement(item.url ? "a" : "div");
                card.className = "eve-assistant-card";
                if (item.url) card.href = item.url;
                card.innerHTML =
                    '<div class="eve-assistant-card-title">' + escapeHtml(item.title) + "</div>" +
                    (item.subtitle ? '<div class="eve-assistant-card-sub">' + escapeHtml(item.subtitle) + "</div>" : "") +
                    (item.meta ? '<div class="eve-assistant-card-meta">' + escapeHtml(item.meta) + "</div>" : "");
                list.appendChild(card);
            });
            wrapper.appendChild(list);
        }

        if (Array.isArray(msg.actions) && msg.actions.length > 0) {
            const actionsRow = document.createElement("div");
            actionsRow.className = "eve-assistant-actions";
            msg.actions.forEach(function (act) {
                if (!act.url) return;
                const a = document.createElement("a");
                a.href = act.url;
                a.className = "eve-btn eve-btn-secondary eve-btn-sm";
                a.textContent = act.label || "Open";
                actionsRow.appendChild(a);
            });
            wrapper.appendChild(actionsRow);
        }

        messagesEl.appendChild(wrapper);
        messagesEl.scrollTop = messagesEl.scrollHeight;
    }

    function appendLoadingIndicator() {
        const loader = document.createElement("div");
        loader.className = "eve-assistant-msg is-assistant";
        loader.id = "eveAssistantLoading";
        loader.innerHTML = '<div class="eve-assistant-bubble eve-assistant-loading">Eve is checking workspace records...</div>';
        messagesEl.appendChild(loader);
        messagesEl.scrollTop = messagesEl.scrollHeight;
    }

    function removeLoadingIndicator() {
        const loader = document.getElementById("eveAssistantLoading");
        if (loader) loader.remove();
    }

    function clearThread() {
        messagesEl.querySelectorAll(".eve-assistant-msg").forEach(function (el) {
            el.remove();
        });
        if (emptyEl) emptyEl.classList.remove("d-none");
    }

    async function loadHistory() {
        if (historyLoaded) return;
        showError("");
        try {
            const resp = await fetch(HISTORY_URL, {
                headers: { "X-Requested-With": "XMLHttpRequest" },
            });
            if (!resp.ok) throw new Error("Unable to load assistant history.");
            const data = await resp.json();
            conversationId = data.conversation_id;
            renderPrompts(data.starter_prompts || []);
            clearThread();
            if (Array.isArray(data.messages) && data.messages.length > 0) {
                data.messages.forEach(appendMessage);
            }
            historyLoaded = true;
        } catch (err) {
            showError(err.message || "Could not load conversation.");
        }
    }

    async function sendMessage(text) {
        const clean = (text || "").trim();
        if (!clean || isBusy) return;

        isBusy = true;
        showError("");
        input.value = "";
        sendBtn.disabled = true;

        appendMessage({ role: "USER", content: clean });
        appendLoadingIndicator();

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
            removeLoadingIndicator();
            if (!resp.ok) {
                showError(data.error || "Eve could not process that request.");
            } else {
                conversationId = data.conversation_id;
                appendMessage({
                    role: "ASSISTANT",
                    content: data.reply,
                    permission_denied: data.permission_denied,
                    items: data.items,
                    actions: data.actions,
                });
            }
        } catch (err) {
            removeLoadingIndicator();
            showError("Network error while contacting Eve. Please try again.");
        } finally {
            isBusy = false;
            sendBtn.disabled = false;
            input.focus();
        }
    }

    function openDrawer() {
        drawer.classList.add("is-open");
        drawer.setAttribute("aria-hidden", "false");
        if (backdrop) backdrop.classList.add("is-open");
        loadHistory();
        setTimeout(function () {
            input.focus();
        }, 120);
    }

    function closeDrawer() {
        drawer.classList.remove("is-open");
        drawer.setAttribute("aria-hidden", "true");
        if (backdrop) backdrop.classList.remove("is-open");
    }

    openBtns.forEach(function (btn) {
        btn.addEventListener("click", function () {
            if (drawer.classList.contains("is-open")) {
                closeDrawer();
            } else {
                openDrawer();
            }
        });
    });

    if (closeBtn) closeBtn.addEventListener("click", closeDrawer);
    if (backdrop) backdrop.addEventListener("click", closeDrawer);

    document.addEventListener("keydown", function (e) {
        if (e.key === "Escape" && drawer.classList.contains("is-open")) {
            closeDrawer();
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
                }
            } catch (err) {
                showError("Could not start a new conversation.");
            }
        });
    }

    form.addEventListener("submit", function (e) {
        e.preventDefault();
        sendMessage(input.value);
    });
})();
