"use strict";
// Dialog buttons
document.querySelectorAll("[data-open]").forEach(b => b.addEventListener("click", () => document.getElementById(b.dataset.open).showModal()));
document.querySelectorAll("[data-close]").forEach(b => b.addEventListener("click", () => b.closest("dialog").close()));
document.querySelectorAll("dialog[data-autoopen]").forEach(d => d.showModal());

// Apply a department role as soon as the user selects it.
document.querySelectorAll("select[data-auto-submit]").forEach(select => {
  select.addEventListener("change", () => select.form.requestSubmit());
});

// Search people and expand each person's editable details in the users table.
const peopleQuery = document.querySelector("[data-people-query]");
if (peopleQuery) {
  const peopleRows = Array.from(document.querySelectorAll("[data-people-row]"));
  const peopleCount = document.querySelector("[data-people-count]");
  const peopleEmpty = document.querySelector("[data-people-empty]");
  const searchPeople = () => {
    const query = peopleQuery.value.trim().toLocaleLowerCase();
    let visible = 0;
    for (const row of peopleRows) {
      const matches = row.dataset.search.toLocaleLowerCase().includes(query);
      row.hidden = !matches;
      const details = document.getElementById(
        row.querySelector("[data-person-toggle]").getAttribute("aria-controls")
      );
      if (!matches) {
        details.hidden = true;
        row.querySelector("[data-person-toggle]").setAttribute("aria-expanded", "false");
      }
      if (matches) visible++;
    }
    peopleCount.textContent = `${visible} ${visible === 1 ? "person" : "people"}`;
    peopleEmpty.hidden = visible !== 0;
  };
  document.querySelector("[data-people-search]").addEventListener("click", searchPeople);
  peopleQuery.addEventListener("keydown", event => {
    if (event.key === "Enter") {
      event.preventDefault();
      searchPeople();
    }
  });
  document.querySelector("[data-people-clear]").addEventListener("click", () => {
    peopleQuery.value = "";
    searchPeople();
    peopleQuery.focus();
  });
  document.querySelectorAll("[data-person-toggle]").forEach(button => {
    button.addEventListener("click", () => {
      const details = document.getElementById(button.getAttribute("aria-controls"));
      details.hidden = !details.hidden;
      button.setAttribute("aria-expanded", String(!details.hidden));
    });
  });
}

// Calendar date pop-up (without JavaScript the link opens a full page instead)
document.querySelectorAll("a[data-day]").forEach(a => a.addEventListener("click", async e => {
  e.preventDefault();
  try {
    const r = await fetch(a.href, {headers: {"X-Fragment": "1"}});
    if (!r.ok || r.redirected) throw new Error();
    document.getElementById("day-body").innerHTML = await r.text();
    document.getElementById("day-dialog").showModal();
  } catch { location.href = a.href; }
}));

// Character counter for reports
document.querySelectorAll("textarea[data-count]").forEach(t => {
  const out = document.createElement("small");
  const show = () => { out.textContent = t.value.length + " / " + t.maxLength + " characters"; };
  t.after(out); t.addEventListener("input", show); show();
});

// Only offer people who belong to the chosen department
document.querySelectorAll("select[data-department]").forEach(dept => {
  const people = dept.form.querySelector("select[data-people]");
  const all = Array.from(people.options);
  const filter = () => {
    const chosen = people.value;
    people.replaceChildren(...all.filter(o => !o.value || o.dataset.depts.split(" ").includes(dept.value)));
    people.value = Array.from(people.options).some(o => o.value === chosen) ? chosen : "";
  };
  dept.addEventListener("change", filter); filter();
});

// Show the report reminder at 6 PM even if the page was opened earlier
const reminder = document.querySelector("[data-wait]");
if (reminder && reminder.hidden) setTimeout(() => { reminder.hidden = false; }, Number(reminder.dataset.wait) * 1000);
