"use strict";

// A Home usa somente a recomendação local de rota, sem conversa ou execução.
function homeComposer() {
  const input = document.getElementById("np-intent");
  const box = document.createElement("section");
  box.className = "v2-composer";
  const label = document.createElement("label");
  label.htmlFor = input.id;
  label.append(LiaV2.icon("idea"), "Descreva sua ideia");
  const action = LiaV2.button("Sugerir rota", {primary: true, symbol: "next"});
  action.setAttribute("aria-haspopup", "dialog");
  action.setAttribute("aria-keyshortcuts", "Control+Enter Meta+Enter");
  action.title = "Sugerir rota (Ctrl+Enter)";
  box.append(label, input, action);
  input.hidden = false;

  function suggest(opener) {
    showNewProject(null, opener);
    if (input.value.trim()) suggestStartRoute();
  }
  action.addEventListener("click", () => suggest(action));
  input.addEventListener("input", () => rememberHomeIdea(input.value));
  input.addEventListener("keydown", event => {
    if (box.hidden || event.key !== "Enter" || event.isComposing ||
        !(event.ctrlKey || event.metaKey) || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if (!event.repeat) suggest(input);
  });

  function display(enabled) {
    box.hidden = !enabled;
  }
  return {box, display};
}
