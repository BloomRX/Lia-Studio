"use strict";

// O texto e o resultado pertencem ao formulário de criação nas duas interfaces.
// A Home usa somente a recomendação local de rota, sem conversa ou execução.
function homeComposer() {
  const input = document.getElementById("np-intent");
  const status = document.getElementById("np-suggestion");
  const box = document.createElement("section");
  box.className = "v2-composer";
  const label = document.createElement("label");
  label.htmlFor = input.id;
  label.append(LiaV2.icon("idea"), "Descreva sua ideia");
  const action = LiaV2.button("Sugerir rota", {primary: true, symbol: "next"});
  action.setAttribute("aria-controls", "np-suggestion newproj");
  action.setAttribute("aria-keyshortcuts", "Control+Enter Meta+Enter");
  action.title = "Sugerir rota (Ctrl+Enter)";
  box.append(label);

  function suggest() {
    if (input.value.trim()) {
      showNewProject();
      document.getElementById("newproj").scrollIntoView({block: "start"});
    }
    suggestStartRoute();
  }
  action.addEventListener("click", suggest);
  input.addEventListener("keydown", event => {
    if (box.hidden || event.key !== "Enter" || event.isComposing ||
        !(event.ctrlKey || event.metaKey) || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if (!event.repeat) suggest();
  });

  function display(enabled) {
    box.hidden = !enabled;
    document.getElementById("classic-assist").hidden = enabled;
    if (enabled) {
      box.append(input, action);
      document.getElementById("v2-home-suggestion").append(status);
    } else {
      document.getElementById("classic-intent").append(input);
      document.getElementById("classic-suggestion").append(status);
    }
  }
  return {box, display};
}
