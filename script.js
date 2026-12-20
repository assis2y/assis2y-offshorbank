const authScreen = document.querySelector("#authScreen");
const authForm = document.querySelector("#authForm");
const authError = document.querySelector("#authError");
const authTitle = document.querySelector("#authTitle");
const authSubmit = document.querySelector("#authSubmit");
const authName = document.querySelector("#authName");
const nameField = document.querySelector("#nameField");
const loginTab = document.querySelector("#loginTab");
const registerTab = document.querySelector("#registerTab");
const balanceElement = document.querySelector("#balance");
const transferModal = document.querySelector("#transferModal");
const transferForm = document.querySelector("#transferForm");
const toast = document.querySelector("#toast");
const sidebar = document.querySelector("#sidebar");
let csrfToken = "";
let registerMode = false;
let balanceVisible = true;
let operationKind = "transfer";
let operationIdempotencyKey = "";
let accountState = null;
let transactionsState = [];

const currency = new Intl.NumberFormat("pt-BR", {
  style: "currency",
  currency: "BRL",
});

function showToast(message) {
  toast.textContent = message;
  toast.classList.add("show");
  clearTimeout(showToast.timer);
  showToast.timer = setTimeout(() => toast.classList.remove("show"), 2800);
}

async function request(path, { method = "GET", body, authenticated = false, headers = {} } = {}) {
  const requestHeaders = { ...headers };
  if (body !== undefined) requestHeaders["Content-Type"] = "application/json";
  if (authenticated && csrfToken) requestHeaders["X-CSRF-Token"] = csrfToken;
  const response = await fetch(path, {
    method,
    credentials: "same-origin",
    headers: requestHeaders,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let result;
  try {
    result = await response.json();
  } catch {
    throw new Error("O servidor retornou uma resposta inválida.");
  }
  if (!response.ok) throw new Error(result.error || "Não foi possível concluir a operação.");
  return result;
}

function setAuthenticated(visible) {
  authScreen.hidden = visible;
  document.body.classList.toggle("signed-out", !visible);
  if (!visible) {
    accountState = null;
    transactionsState = [];
    csrfToken = "";
  }
}

function setAuthMode(createAccount) {
  registerMode = createAccount;
  nameField.hidden = !createAccount;
  authName.required = createAccount;
  document.querySelector("#authPassword").autocomplete = createAccount ? "new-password" : "current-password";
  loginTab.classList.toggle("active", !createAccount);
  registerTab.classList.toggle("active", createAccount);
  loginTab.setAttribute("aria-selected", String(!createAccount));
  registerTab.setAttribute("aria-selected", String(createAccount));
  authTitle.textContent = createAccount ? "Crie sua conta demo" : "Bem-vindo de volta";
  authSubmit.textContent = createAccount ? "Criar conta" : "Entrar";
  authError.hidden = true;
}

function setBalance(cents) {
  balanceElement.textContent = balanceVisible ? currency.format(cents / 100) : "R$ ••••••";
  document.querySelector("#eyeButton").setAttribute(
    "aria-label",
    balanceVisible ? "Ocultar saldo" : "Mostrar saldo",
  );
}

function transactionKindLabel(transaction) {
  if (transaction.kind === "credit") return "Crédito demonstrativo";
  if (transaction.kind === "transfer") return "Transferência simulada";
  if (transaction.kind === "payment") return "Pagamento simulado";
  if (transaction.kind === "recharge") return "Recarga simulada";
  return "Movimentação";
}

function renderTransactions(transactions) {
  const container = document.querySelector("#transactions");
  container.replaceChildren();
  const query = document.querySelector("#searchInput").value.toLowerCase().trim();
  const filtered = transactions.filter((item) =>
    `${item.description} ${transactionKindLabel(item)}`.toLowerCase().includes(query),
  );
  if (filtered.length === 0) {
    const empty = document.createElement("p");
    empty.className = "transactions-empty";
    empty.textContent = query ? "Nenhuma movimentação corresponde à busca." : "Suas movimentações aparecerão aqui.";
    container.append(empty);
    return;
  }
  const dateFormatter = new Intl.DateTimeFormat("pt-BR", { dateStyle: "medium", timeStyle: "short" });
  for (const transaction of filtered) {
    const row = document.createElement("article");
    row.className = "transaction";
    const icon = document.createElement("span");
    icon.className = `transaction-icon ${transaction.direction === "in" ? "green" : "purple"}`;
    icon.setAttribute("aria-hidden", "true");
    icon.textContent = transaction.direction === "in" ? "+" : "−";
    const info = document.createElement("div");
    info.className = "transaction-info";
    const description = document.createElement("strong");
    description.textContent = transaction.description;
    const kind = document.createElement("span");
    kind.textContent = transactionKindLabel(transaction);
    info.append(description, kind);
    const date = document.createElement("time");
    date.dateTime = transaction.createdAt;
    date.textContent = dateFormatter.format(new Date(transaction.createdAt));
    const amount = document.createElement("strong");
    amount.className = `amount ${transaction.direction === "in" ? "positive" : "negative"}`;
    amount.textContent = `${transaction.direction === "in" ? "+" : "−"} ${currency.format(transaction.amountCents / 100)}`;
    row.append(icon, info, date, amount);
    container.append(row);
  }
}

function updateDashboard(data) {
  accountState = data.account;
  transactionsState = data.transactions;
  const name = data.user.name;
  const firstName = name.trim().split(/\s+/)[0];
  document.querySelector("#greetingName").textContent = firstName;
  document.querySelector("#profileName").textContent = name;
  document.querySelector("#profileEmail").textContent = data.user.email;
  document.querySelector("#cardName").textContent = name.toLocaleUpperCase("pt-BR");
  document.querySelector("#accountNumber").textContent = `•••• ${data.account.number}`;
  setBalance(data.account.balanceCents);
  const month = new Date().toISOString().slice(0, 7);
  const monthTransactions = data.transactions.filter((item) => item.createdAt.startsWith(month));
  const income = monthTransactions
    .filter((item) => item.direction === "in")
    .reduce((sum, item) => sum + item.amountCents, 0);
  const expenses = monthTransactions
    .filter((item) => item.direction === "out")
    .reduce((sum, item) => sum + item.amountCents, 0);
  document.querySelector("#incomeTotal").textContent = currency.format(income / 100);
  document.querySelector("#expenseTotal").textContent = currency.format(expenses / 100);
  document.querySelector("#blockCard").textContent = data.account.cardActive ? "Bloquear" : "Desbloquear";
  document.querySelector(".active-dot").style.background = data.account.cardActive ? "#a6c348" : "#e58a64";
  document.querySelector(".card-controls span:nth-child(2)").textContent =
    data.account.cardActive ? "Cartão demo ativo" : "Cartão demo bloqueado";
  renderTransactions(transactionsState);
  setAuthenticated(true);
}

async function loadSession() {
  try {
    const session = await request("/api/session");
    if (!session.authenticated) {
      setAuthenticated(false);
      return;
    }
    csrfToken = session.csrfToken;
    updateDashboard(session);
  } catch (error) {
    setAuthenticated(false);
    authError.textContent = error.message;
    authError.hidden = false;
  }
}

loginTab.addEventListener("click", () => setAuthMode(false));
registerTab.addEventListener("click", () => setAuthMode(true));

authForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  authSubmit.disabled = true;
  authSubmit.textContent = "Aguarde…";
  authError.hidden = true;
  const payload = {
    email: document.querySelector("#authEmail").value.trim(),
    password: document.querySelector("#authPassword").value,
  };
  if (registerMode) payload.name = authName.value.trim();
  try {
    await request(registerMode ? "/api/register" : "/api/login", { method: "POST", body: payload });
    authForm.reset();
    await loadSession();
  } catch (error) {
    authError.textContent = error.message;
    authError.hidden = false;
  } finally {
    authSubmit.disabled = false;
    authSubmit.textContent = registerMode ? "Criar conta" : "Entrar";
  }
});

document.querySelector("#eyeButton").addEventListener("click", () => {
  balanceVisible = !balanceVisible;
  if (accountState) setBalance(accountState.balanceCents);
});

document.querySelector("#copyAccount").addEventListener("click", async () => {
  if (!accountState) return;
  try {
    await navigator.clipboard.writeText(accountState.number);
    showToast("Número demonstrativo da conta copiado");
  } catch {
    showToast("Não foi possível acessar a área de transferência.");
  }
});

function openOperation(kind) {
  operationKind = kind;
  operationIdempotencyKey = crypto.randomUUID();
  const labels = {
    transfer: { eyebrow: "Nova transferência", title: "Transferir dinheiro", button: "Continuar", recipient: "Destinatário", placeholder: "Nome ou identificador demonstrativo" },
    payment: { eyebrow: "Novo pagamento", title: "Pagar uma conta", button: "Simular pagamento", recipient: "Descrição do pagamento", placeholder: "Ex.: conta de energia" },
    recharge: { eyebrow: "Nova recarga", title: "Recarregar celular", button: "Simular recarga", recipient: "Número ou identificação", placeholder: "Número demonstrativo" },
  };
  const config = labels[kind];
  document.querySelector("#modalEyebrow").textContent = config.eyebrow;
  document.querySelector("#modalTitle").textContent = config.title;
  document.querySelector("#transferForm label").firstChild.textContent = `${config.recipient} `;
  document.querySelector("#recipient").placeholder = config.placeholder;
  document.querySelector("#transferForm .submit-button").textContent = config.button;
  transferModal.classList.add("open");
  transferModal.setAttribute("aria-hidden", "false");
  setTimeout(() => document.querySelector("#recipient").focus(), 180);
}

function closeOperation() {
  transferModal.classList.remove("open");
  transferModal.setAttribute("aria-hidden", "true");
  transferForm.reset();
  operationIdempotencyKey = "";
}

document.querySelector("#transferButton").addEventListener("click", () => openOperation("transfer"));
document.querySelector("#paymentButton").addEventListener("click", () => openOperation("payment"));
document.querySelector("#rechargeButton").addEventListener("click", () => openOperation("recharge"));
document.querySelector("#depositButton").addEventListener("click", () => {
  showToast("Depósitos reais não estão disponíveis no ambiente demonstrativo.");
});
document.querySelector("#closeModal").addEventListener("click", closeOperation);
transferModal.addEventListener("click", (event) => {
  if (event.target === transferModal) closeOperation();
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") closeOperation();
});

transferForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const submit = transferForm.querySelector(".submit-button");
  submit.disabled = true;
  try {
    const endpoint = {
      transfer: "/api/transfers",
      payment: "/api/payments",
      recharge: "/api/recharges",
    }[operationKind];
    await request(endpoint, {
      method: "POST",
      authenticated: true,
      headers: { "Idempotency-Key": operationIdempotencyKey },
      body: {
        recipient: document.querySelector("#recipient").value.trim(),
        amount: document.querySelector("#amount").value,
      },
    });
    closeOperation();
    const session = await request("/api/session");
    csrfToken = session.csrfToken;
    updateDashboard(session);
    showToast("Operação demonstrativa registrada; nenhum dinheiro real foi movimentado.");
  } catch (error) {
    showToast(error.message);
  } finally {
    submit.disabled = false;
  }
});

document.querySelectorAll(".nav-item").forEach((item) => {
  item.addEventListener("click", () => {
    document.querySelectorAll(".nav-item").forEach((navItem) => navItem.classList.remove("active"));
    item.classList.add("active");
    sidebar.classList.remove("open");
    if (item.dataset.section !== "Visão geral") {
      const notices = {
        "Cartões": "Cartão apenas demonstrativo; não há emissão ou rede de pagamentos.",
        "Transações": "O histórico contém apenas operações registradas neste navegador.",
        "Pagamentos": "Pagamentos externos não estão conectados.",
        "Investimentos": "Investimentos não estão disponíveis nesta demonstração.",
        "Configurações": "Para sair, use o botão no rodapé do menu.",
      };
      showToast(notices[item.dataset.section] || `${item.dataset.section} selecionado`);
    }
  });
});

document.querySelector("#menuButton").addEventListener("click", () => sidebar.classList.toggle("open"));
document.querySelector("#searchInput").addEventListener("input", () => renderTransactions(transactionsState));

document.querySelector("#blockCard").addEventListener("click", async () => {
  if (!accountState) return;
  try {
    const result = await request("/api/card", {
      method: "POST",
      authenticated: true,
      body: { active: !accountState.cardActive },
    });
    accountState.cardActive = result.active;
    updateDashboard({ user: { name: document.querySelector("#profileName").textContent, email: document.querySelector("#profileEmail").textContent }, account: accountState, transactions: transactionsState });
    showToast(result.active ? "Cartão demonstrativo desbloqueado." : "Cartão demonstrativo bloqueado.");
  } catch (error) {
    showToast(error.message);
  }
});

document.querySelector(".profile").addEventListener("click", async () => {
  try {
    await request("/api/logout", { method: "POST", authenticated: true, body: {} });
    setAuthenticated(false);
    setAuthMode(false);
    showToast("Sessão encerrada.");
  } catch (error) {
    showToast(error.message);
  }
});

document.querySelector("#viewAll").addEventListener("click", () => {
  document.querySelector("#transactions").scrollIntoView({ behavior: "smooth", block: "nearest" });
});

setAuthMode(false);
loadSession();
