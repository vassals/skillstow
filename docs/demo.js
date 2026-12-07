"use strict";

const input = document.getElementById("archive");
const button = document.getElementById("choose");
const expected = document.getElementById("expected").textContent.trim();
const status = document.getElementById("status");
const maxBytes = 40 * 1024 * 1024;
let revision = 0;

function show(message, state) {
  status.hidden = false;
  status.dataset.state = state;
  status.textContent = message;
}

if (globalThis.crypto?.subtle) {
  button.hidden = false;
  button.addEventListener("click", () => input.click());
  input.addEventListener("change", async () => {
    const file = input.files[0];
    const current = ++revision;
    input.value = "";
    if (!file) return;
    if (file.size > maxBytes) {
      show("Choose a file smaller than 40 MiB for this demo.", "error");
      return;
    }
    show("Checking the fingerprint…", "pending");
    try {
      const bytes = await file.arrayBuffer();
      const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
      const hex = Array.from(digest, byte => byte.toString(16).padStart(2, "0")).join("");
      if (current !== revision) return;
      if (hex === expected) {
        show("Exact match: the file has the same SHA-256 as the sample ZIP.", "success");
      } else {
        show("This file is not the sample ZIP. Use skillstow verify to inspect a different bundle.", "error");
      }
    } catch {
      if (current === revision) show("Couldn't read the file. Try selecting it again.", "error");
    }
  });
}
