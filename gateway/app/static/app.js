(() => {
    "use strict";

    const state = {
        userId: localStorage.getItem("vyshmarket_user_id") || "user-1",
        account: null,
        orders: [],
        ordersRefreshInFlight: false,
    };

    const $ = (id) => document.getElementById(id);

    function generateId(prefix) {
        const random = (window.crypto && typeof window.crypto.randomUUID === "function")
            ? window.crypto.randomUUID()
            : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
        return `${prefix}-${random}`;
    }

    function requestHeaders(extra = {}) {
        return Object.assign(
            {
                "X-User-Id": state.userId,
                "X-Correlation-Id": generateId("corr"),
            },
            extra
        );
    }

    async function api(path, options = {}) {
        const requestOptions = {
            method: options.method || "GET",
            headers: requestHeaders(options.headers || {}),
        };
        if (options.body !== undefined) {
            requestOptions.headers["Content-Type"] = "application/json";
            requestOptions.body = JSON.stringify(options.body);
        }

        const response = await fetch(path, requestOptions);
        const text = await response.text();
        let data = null;
        if (text) {
            try {
                data = JSON.parse(text);
            } catch {
                data = text;
            }
        }

        if (!response.ok) {
            const message = data && data.error && data.error.message
                ? data.error.message
                : (typeof data === "string" && data ? data : `Ошибка запроса (${response.status})`);
            const error = new Error(message);
            error.status = response.status;
            error.code = data && data.error ? data.error.code : null;
            throw error;
        }
        return data;
    }

    function notify(message, type = "success") {
        const stack = $("notifications");
        if (!stack) return;
        const node = document.createElement("div");
        node.className = `flash ${type}`;
        node.textContent = message;
        stack.appendChild(node);
        window.setTimeout(() => node.remove(), type === "error" ? 8000 : 5000);
    }

    function formatMoney(kopecks) {
        if (kopecks === null || kopecks === undefined) return "—";
        return `${(kopecks / 100).toLocaleString("ru-RU", {
            minimumFractionDigits: 2,
            maximumFractionDigits: 2,
        })} ₽`;
    }

    function rublesToKopecks(value) {
        const normalized = String(value).replace(",", ".").trim();
        const number = Number(normalized);
        if (!Number.isFinite(number) || number <= 0) {
            throw new Error("Введите положительную сумму");
        }
        const kopecks = Math.round(number * 100);
        if (kopecks <= 0) {
            throw new Error("Введите положительную сумму");
        }
        return kopecks;
    }

    function renderAccount() {
        const created = Boolean(state.account);
        const pill = $("account-status-pill");
        pill.textContent = created ? "активен" : "не создан";
        pill.className = `pill ${created ? "passed" : "pending"}`;

        $("stat-balance").textContent = created ? formatMoney(state.account.balance) : "—";
        $("stat-account-note").textContent = created
            ? `ID: ${state.userId}`
            : "счёт не создан";
        $("balance-value").textContent = created ? formatMoney(state.account.balance) : "—";
        $("balance-note").textContent = created
            ? `Баланс счёта пользователя ${state.userId}.`
            : "Создайте счёт, чтобы оплачивать заказы.";

        $("create-account-btn").classList.toggle("hidden", created);
        $("topup-btn").disabled = !created;
        $("topup-amount").disabled = !created;
    }

    function renderOrders() {
        const tbody = $("orders-body");
        tbody.innerHTML = "";
        const empty = state.orders.length === 0;
        $("orders-empty").classList.toggle("hidden", !empty);
        $("orders-table-wrap").classList.toggle("hidden", empty);

        const statusMeta = {
            NEW: { label: "NEW · в обработке", cls: "pending" },
            FINISHED: { label: "FINISHED · оплачен", cls: "passed" },
            CANCELLED: { label: "CANCELLED · отменён", cls: "failed" },
        };

        for (const order of state.orders) {
            const tr = document.createElement("tr");

            const idCell = document.createElement("td");
            const code = document.createElement("code");
            code.className = "order-id";
            code.textContent = order.id;
            code.title = order.id;
            idCell.appendChild(code);

            const descriptionCell = document.createElement("td");
            descriptionCell.textContent = order.description;

            const amountCell = document.createElement("td");
            amountCell.className = "amount-cell";
            amountCell.textContent = formatMoney(order.amount);

            const statusCell = document.createElement("td");
            const meta = statusMeta[order.status] || { label: order.status, cls: "" };
            const pill = document.createElement("span");
            pill.className = `pill status-pill ${meta.cls}`;
            pill.textContent = meta.label;
            statusCell.appendChild(pill);

            tr.append(idCell, descriptionCell, amountCell, statusCell);
            tbody.appendChild(tr);
        }

        $("stat-orders").textContent = String(state.orders.length);
        $("stat-new").textContent = String(
            state.orders.filter((order) => order.status === "NEW").length
        );
        $("stat-finished").textContent = String(
            state.orders.filter((order) => order.status === "FINISHED").length
        );
    }

    async function loadAccount(showErrors = false) {
        try {
            state.account = await api("/api/payments/accounts/balance");
        } catch (error) {
            if (error.status === 404) {
                state.account = null;
            } else if (showErrors) {
                notify(error.message, "error");
            } else {
                console.error(error);
            }
        }
        renderAccount();
    }

    async function loadOrders({ silent = false } = {}) {
        if (state.ordersRefreshInFlight) return;
        state.ordersRefreshInFlight = true;
        try {
            const previousStatuses = new Map(
                state.orders.map((order) => [order.id, order.status])
            );
            const data = await api("/api/orders");
            state.orders = Array.isArray(data.orders) ? data.orders : [];
            renderOrders();

            const paymentJustFinished = state.orders.some((order) => {
                const previous = previousStatuses.get(order.id);
                return previous === "NEW"
                    && (order.status === "FINISHED" || order.status === "CANCELLED");
            });
            if (paymentJustFinished) {
                await loadAccount(false);
            }
        } catch (error) {
            if (!silent) notify(error.message, "error");
            else console.error(error);
        } finally {
            state.ordersRefreshInFlight = false;
        }
    }

    async function refreshAll({ showErrors = false } = {}) {
        await loadAccount(showErrors);
        await loadOrders({ silent: !showErrors });
    }

    function applyUserId(nextUserId) {
        const cleaned = String(nextUserId || "").trim();
        if (!cleaned) {
            notify("Укажите ID пользователя", "error");
            return;
        }
        state.userId = cleaned;
        localStorage.setItem("vyshmarket_user_id", cleaned);
        $("topbar-user-id").textContent = cleaned;
        $("user-id-input").value = cleaned;
        state.account = null;
        state.orders = [];
        renderAccount();
        renderOrders();
        refreshAll({ showErrors: true });
    }

    async function createAccount() {
        try {
            const account = await api("/api/payments/accounts", { method: "POST" });
            state.account = account;
            renderAccount();
            notify(`Счёт для «${state.userId}» готов. Баланс: ${formatMoney(account.balance)}.`, "success");
        } catch (error) {
            notify(error.message, "error");
        }
    }

    async function topUp(event) {
        event.preventDefault();
        try {
            const amount = rublesToKopecks($("topup-amount").value);
            const account = await api("/api/payments/accounts/top-up", {
                method: "POST",
                headers: { "Idempotency-Key": generateId("topup") },
                body: { amount },
            });
            state.account = account;
            renderAccount();
            $("topup-amount").value = "";
            notify(`Счёт пополнен на ${formatMoney(amount)}.`, "success");
        } catch (error) {
            notify(error.message, "error");
        }
    }

    async function createOrder(description, amountKopecks) {
        try {
            const order = await api("/api/orders", {
                method: "POST",
                headers: { "Idempotency-Key": generateId("order") },
                body: { amount: amountKopecks, description },
            });
            notify(
                `Заказ «${order.description}» создан (${formatMoney(order.amount)}). Оплата обрабатывается асинхронно.`,
                "success"
            );
            await loadOrders();
        } catch (error) {
            notify(error.message, "error");
        }
    }

    function bindEvents() {
        $("user-form").addEventListener("submit", (event) => {
            event.preventDefault();
            applyUserId($("user-id-input").value);
        });

        $("create-account-btn").addEventListener("click", createAccount);
        $("refresh-account-btn").addEventListener("click", () => loadAccount(true));
        $("topup-form").addEventListener("submit", topUp);
        $("refresh-orders-btn").addEventListener("click", () => loadOrders());

        document.querySelectorAll("[data-order-description]").forEach((button) => {
            button.addEventListener("click", () => {
                const description = button.dataset.orderDescription;
                const amount = Number(button.dataset.orderAmount);
                createOrder(description, amount);
            });
        });

        $("custom-order-form").addEventListener("submit", async (event) => {
            event.preventDefault();
            try {
                const description = $("custom-order-description").value.trim();
                if (!description) throw new Error("Введите описание заказа");
                const amount = rublesToKopecks($("custom-order-amount").value);
                await createOrder(description, amount);
                $("custom-order-description").value = "";
                $("custom-order-amount").value = "";
            } catch (error) {
                notify(error.message, "error");
            }
        });
    }

    function init() {
        $("user-id-input").value = state.userId;
        $("topbar-user-id").textContent = state.userId;
        bindEvents();
        renderAccount();
        renderOrders();
        refreshAll({ showErrors: false });
        window.setInterval(() => {
            if (!document.hidden) loadOrders({ silent: true });
        }, 2000);
    }

    document.addEventListener("DOMContentLoaded", init);
})();
