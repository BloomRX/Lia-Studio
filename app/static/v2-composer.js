"use strict";

// A ideia só passa para o rascunho do projeto. Criar nunca envia uma mensagem.
function homeComposer() {
  const input = document.getElementById("np-intent");
  const box = document.createElement("section");
  box.className = "v2-composer";
  const label = document.createElement("label");
  label.htmlFor = input.id;
  label.append(LiaV2.icon("idea"), "Descreva sua ideia");
  const desktop = window.LiaConversation?.desktop;
  const title = desktop ? "Criar e conversar" : "Sugerir rota";
  const action = LiaV2.button(title, {primary: true, symbol: "next"});
  if (!desktop) action.setAttribute("aria-haspopup", "dialog");
  action.setAttribute("aria-keyshortcuts", "Control+Enter Meta+Enter");
  action.title = title + " (Ctrl+Enter)";
  box.append(label, input, action);
  input.hidden = false;

  function suggest(opener) {
    showNewProject(null, opener, true);
    if (input.value.trim()) suggestStartRoute();
  }
  if (desktop) {
    const options = LiaV2.button("Sugerir rota");
    options.setAttribute("aria-haspopup", "dialog");
    options.addEventListener("click", () => suggest(options));
    const heading = document.createElement("div");
    heading.className = "chat-actions idea-heading";
    heading.append(label, options);
    box.prepend(heading);
    input.placeholder = "Vamos criar “Meu projeto” e abrir sua ideia no Chat, sem enviar.";
  }
  async function start(opener) {
    if (!desktop) return suggest(opener);
    if (creating || creationDialog.open) return;
    const idea = input.value;
    if (!idea.trim()) return showNewProject("other", opener);
    const hash = location.hash;
    creating = true;
    action.setAttribute("aria-disabled", "true");
    try {
      const project = await window.LiaConversation.create("Meu projeto", "other", "chat");
      if (!project.id) throw new Error("O Studio não confirmou a criação.");
      projectChat(project.id).draft = idea;
      if (!input.isConnected || location.hash !== hash || creationDialog.open || input.value !== idea) {
        toast("Projeto criado. A ideia original ficou no Chat e o texto atual foi mantido.");
        return;
      }
      input.value = "";
      rememberHomeIdea("");
      location.hash = projectChatLink(project.id);
    } catch (error) {
      if (input.isConnected && location.hash === hash) {
        creating = false;
        showNewProject("other", opener);
        creationError(error.message);
      }
    } finally {
      creating = false;
      action.setAttribute("aria-disabled", "false");
    }
  }
  action.addEventListener("click", () => start(action));
  input.addEventListener("input", () => rememberHomeIdea(input.value));
  input.addEventListener("keydown", event => {
    if (box.hidden || event.key !== "Enter" || event.isComposing ||
        !(event.ctrlKey || event.metaKey) || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if (!event.repeat) start(input);
  });

  function display(enabled) {
    box.hidden = !enabled;
  }
  return {box, display};
}
