const quizForm = document.querySelector("#taste-form");

if (quizForm) {
  const searchInput = document.querySelector("#taste-book-query");
  const options = document.querySelector("#book-options");
  const selectedBooks = document.querySelector("#selected-books");
  const feedback = document.querySelector("#quiz-feedback");
  const submitButton = document.querySelector("#find-my-books");
  const limit = Number(quizForm.dataset.limit);
  let searchTimer;
  let searchRequest;

  function selectedIsbns() {
    return [...selectedBooks.querySelectorAll(".selected-book")].map(book => book.dataset.isbn);
  }

  function updateChoiceState(message) {
    const isbns = selectedIsbns();
    submitButton.disabled = isbns.length === 0;
    feedback.textContent = message ?? (isbns.length ? `${isbns.length} of ${limit} books chosen` : "");
    for (const button of document.querySelectorAll(".starter-book")) {
      button.setAttribute("aria-pressed", String(isbns.includes(button.dataset.isbn)));
    }
  }

  function addBook(isbn, title) {
    const isbns = selectedIsbns();
    if (isbns.includes(isbn)) {
      updateChoiceState("You’ve already chosen that book.");
      return;
    }
    if (isbns.length >= limit) {
      updateChoiceState(`Choose up to ${limit} books. Remove one to add another.`);
      return;
    }
    const chip = document.createElement("span");
    chip.className = "selected-book";
    chip.dataset.isbn = isbn;
    const name = document.createElement("span");
    name.textContent = title;
    const hidden = document.createElement("input");
    hidden.type = "hidden";
    hidden.name = "isbn";
    hidden.value = isbn;
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "remove-book";
    remove.setAttribute("aria-label", `Remove ${title}`);
    remove.textContent = "×";
    chip.append(name, hidden, remove);
    selectedBooks.append(chip);
    updateChoiceState();
  }

  function displayOptions(books) {
    options.replaceChildren();
    if (!books.length) {
      options.textContent = "No matching books. Try another title or author.";
      return;
    }
    for (const book of books) {
      const option = document.createElement("button");
      option.type = "button";
      option.className = "quiz-option seed-choice";
      option.dataset.isbn = book.isbn;
      option.dataset.title = book.title;
      const title = document.createElement("strong");
      title.textContent = book.title;
      const author = document.createElement("small");
      author.textContent = book.author || "Author unavailable";
      option.append(title, author);
      options.append(option);
    }
  }

  searchInput.addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchRequest?.abort();
    const query = searchInput.value.trim();
    if (query.length < 2) {
      options.replaceChildren();
      return;
    }
    options.textContent = "Searching books…";
    searchTimer = setTimeout(async () => {
      const controller = new AbortController();
      searchRequest = controller;
      const url = new URL(quizForm.dataset.optionsUrl, location.origin);
      url.searchParams.set("q", query);
      try {
        const response = await fetch(url, { signal: controller.signal });
        if (!response.ok) throw new Error("Search request failed");
        const books = await response.json();
        if (searchRequest === controller) displayOptions(books);
      } catch (error) {
        if (error.name !== "AbortError" && searchRequest === controller) {
          options.textContent = "Book search could not load. Try again.";
        }
      }
    }, 250);
  });

  searchInput.addEventListener("keydown", event => {
    if (event.key === "Enter") {
      event.preventDefault();
      options.querySelector(".quiz-option")?.click();
    }
  });

  quizForm.addEventListener("click", event => {
    const remove = event.target.closest(".remove-book");
    if (remove) {
      remove.closest(".selected-book").remove();
      updateChoiceState();
      return;
    }
    const choice = event.target.closest(".seed-choice");
    if (choice) {
      addBook(choice.dataset.isbn, choice.dataset.title);
      if (options.contains(choice)) {
        searchInput.value = "";
        options.replaceChildren();
        searchInput.focus();
      }
    }
  });

  quizForm.addEventListener("submit", event => {
    if (!selectedIsbns().length) {
      event.preventDefault();
      updateChoiceState("Choose a book you enjoyed first.");
      searchInput.focus();
    }
  });

  updateChoiceState();
}
