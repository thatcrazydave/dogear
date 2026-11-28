const shelfKey = "dogear.shelf";
const shelfLimit = Number(document.body.dataset.shelfLimit);
const shelfContent = document.querySelector("#shelf-content");
const announcement = document.querySelector("#announcement");
let shelfIsbns = [];
let shelfRequest;

function readShelf() {
  try {
    const stored = JSON.parse(localStorage.getItem(shelfKey) ?? "[]");
    return Array.isArray(stored)
      ? [...new Set(stored.filter(isbn => typeof isbn === "string" && isbn.length > 0 && isbn.length <= 32))].slice(0, shelfLimit)
      : [];
  } catch {
    return [];
  }
}

function report(message, isError = false) {
  announcement.textContent = message;
  announcement.classList.toggle("sr-only", !isError);
  announcement.classList.toggle("notice", isError);
}

function showCover(img) {
  if (img.naturalWidth > 2 && img.naturalHeight > 2) {
    img.classList.add("is-ready");
  }
}

function updateCards(root = document) {
  for (const img of root.querySelectorAll(".cover img")) {
    showCover(img);
  }
  for (const button of root.querySelectorAll("[data-shelf-isbn]")) {
    const saved = shelfIsbns.includes(button.dataset.shelfIsbn);
    button.setAttribute("aria-pressed", String(saved));
    const label = button.querySelector("[data-shelf-label]");
    if (label) {
      label.textContent = saved ? "Remove from my shelf" : "Save to my shelf";
    }
    button.hidden = false;
  }
}

async function loadShelf(restoreFocus = false) {
  if (!shelfContent) return;
  shelfRequest?.abort();
  const controller = new AbortController();
  shelfRequest = controller;
  const url = new URL(shelfContent.dataset.shelfUrl, location.origin);
  for (const isbn of shelfIsbns) url.searchParams.append("isbn", isbn);
  shelfContent.setAttribute("aria-busy", "true");

  try {
    const response = await fetch(url, { signal: controller.signal, cache: "no-store" });
    if (!response.ok) throw new Error("Shelf request failed");
    const fragment = new DOMParser().parseFromString(await response.text(), "text/html");
    if (shelfRequest !== controller) return;
    shelfContent.replaceChildren(...fragment.body.children);
    updateCards(shelfContent);
    if (restoreFocus) shelfContent.querySelector("button, a")?.focus();
  } catch (error) {
    if (error.name === "AbortError") return;
    const retry = document.createElement("button");
    retry.className = "primary-button";
    retry.textContent = "Retry loading your shelf";
    retry.addEventListener("click", () => loadShelf(true));
    shelfContent.replaceChildren(retry);
    if (restoreFocus) retry.focus();
    report("Your shelf could not be loaded.", true);
  } finally {
    if (shelfRequest === controller) shelfContent.setAttribute("aria-busy", "false");
  }
}

document.addEventListener("load", event => {
  if (event.target instanceof HTMLImageElement && event.target.closest(".cover")) {
    showCover(event.target);
  }
}, true);

document.addEventListener("click", event => {
  const button = event.target.closest("[data-shelf-isbn]");
  if (!button) return;
  const isbn = button.dataset.shelfIsbn;
  const saved = shelfIsbns.includes(isbn);
  if (!saved && shelfIsbns.length >= shelfLimit) {
    report(`Your shelf is full. Remove a book before saving more than ${shelfLimit}.`, true);
    return;
  }
  const updated = saved ? shelfIsbns.filter(entry => entry !== isbn) : [isbn, ...shelfIsbns];
  try {
    localStorage.setItem(shelfKey, JSON.stringify(updated));
  } catch {
    report("This browser could not save your shelf.", true);
    return;
  }
  shelfIsbns = updated;
  updateCards();
  report(saved ? "Book removed from your shelf." : "Book saved to your shelf.");
  loadShelf(shelfContent?.contains(button));
});

function syncShelf() {
  shelfIsbns = readShelf();
  updateCards();
  loadShelf();
}

window.addEventListener("storage", event => {
  if (event.key === shelfKey || event.key === null) syncShelf();
});
window.addEventListener("pageshow", event => {
  if (event.persisted) syncShelf();
});
syncShelf();
