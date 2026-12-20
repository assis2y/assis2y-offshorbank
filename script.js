const balance = document.querySelector("#balance");
const eyeButton = document.querySelector("#eyeButton");
const transferModal = document.querySelector("#transferModal");
const transferButton = document.querySelector("#transferButton");
const closeModal = document.querySelector("#closeModal");
const transferForm = document.querySelector("#transferForm");
const toast = document.querySelector("#toast");
const sidebar = document.querySelector("#sidebar");
const menuButton = document.querySelector("#menuButton");
let balanceVisible = true;

function showToast(message) {
  toast.textContent = message;
  toast.classList.add("show");
  clearTimeout(showToast.timer);
  showToast.timer = setTimeout(() => toast.classList.remove("show"), 2400);
}

eyeButton.addEventListener("click", () => {
  balanceVisible = !balanceVisible;
  balance.textContent = balanceVisible ? "R$ 48.256,80" : "R$ ••••••";
  eyeButton.setAttribute("aria-label", balanceVisible ? "Ocultar saldo" : "Mostrar saldo");
});

document.querySelector("#copyAccount").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText("0004821");
    showToast("Dados da conta copiados");
  } catch {
    showToast("Conta: 0004821");
  }
});

transferButton.addEventListener("click", () => {
  transferModal.classList.add("open");
  transferModal.setAttribute("aria-hidden", "false");
  setTimeout(() => document.querySelector("#recipient").focus(), 180);
});

function closeTransferModal() {
  transferModal.classList.remove("open");
  transferModal.setAttribute("aria-hidden", "true");
  transferForm.reset();
}

closeModal.addEventListener("click", closeTransferModal);
transferModal.addEventListener("click", (event) => {
  if (event.target === transferModal) closeTransferModal();
});

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") closeTransferModal();
});

transferForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const recipient = document.querySelector("#recipient").value.trim();
  const amountInput = document.querySelector("#amount");
  const amount = Number(amountInput.value);
  if (!recipient || !amount || amount <= 0) return;
  closeTransferModal();
  showToast(`Transferência de R$ ${amount.toLocaleString("pt-BR", { minimumFractionDigits: 2 })} iniciada`);
});

document.querySelectorAll("[data-toast]").forEach((button) => {
  button.addEventListener("click", () => showToast(button.dataset.toast));
});

document.querySelectorAll(".nav-item").forEach((item) => {
  item.addEventListener("click", () => {
    document.querySelectorAll(".nav-item").forEach((navItem) => navItem.classList.remove("active"));
    item.classList.add("active");
    sidebar.classList.remove("open");
    if (item.dataset.section !== "Visão geral") showToast(`${item.dataset.section} selecionado`);
  });
});

menuButton.addEventListener("click", () => sidebar.classList.toggle("open"));

document.querySelector("#searchInput").addEventListener("input", (event) => {
  const query = event.target.value.toLowerCase().trim();
  document.querySelectorAll(".transaction").forEach((transaction) => {
    transaction.hidden = Boolean(query) && !transaction.dataset.search.includes(query);
  });
});

document.querySelector("#blockCard").addEventListener("click", (event) => {
  const active = event.target.textContent === "Desbloquear";
  event.target.textContent = active ? "Bloquear" : "Desbloquear";
  document.querySelector(".active-dot").style.background = active ? "#a6c348" : "#e58a64";
  document.querySelector(".card-controls span:nth-child(2)").textContent = active ? "Cartão ativo" : "Cartão bloqueado";
  showToast(active ? "Cartão desbloqueado" : "Cartão bloqueado");
});

document.querySelector("#viewAll").addEventListener("click", () => showToast("Todas as transações carregadas"));
