"use strict";

/* Unreal UBT / Automation / pacote: renderer local, com histórico compartilhado. */
window.mountUnrealPanel = async function mountUnrealPanel(pid, tasks, archived, stage = "preparation") {
  const host = document.getElementById("unreal-workspace");
  if (!host) return;
  const token = {};
  host.unrealMount = token;
  const current = () => document.getElementById("unreal-workspace") === host && host.unrealMount === token;
  const base = "/api/projects/" + encodeURIComponent(pid) + "/unreal";
  const node = (tag, props = {}, ...children) => {
    const element = Object.assign(document.createElement(tag), props);
    children.forEach(child => element.append(child));
    return element;
  };
  const field = (title, control) => node("label", {}, title, control);
  const option = (label, value) => node("option", {textContent: label, value});
  const actionName = (action, configuration) => ({build: "Build UBT", test: "Automation", package: "Pacote Win64 " + (configuration || "Development"),
    "mcp-tags": "Gameplay Tags · Unreal MCP",
    "mcp-plugins": "Plugins do editor · Unreal MCP",
    playtest: "Playtest do pacote Win64"})[action] || action;
  const statusNames = new Map([
    ["running", "Em andamento"], ["completed", "Concluída"], ["failed", "Falhou"],
    ["cancelled", "Cancelada"], ["cancellation_pending", "Cancelamento solicitado"],
    ["interrupted", "Interrompida; desfecho desconhecido"],
  ]);
  const status = node("p", {role: "status", className: "muted"}, "Carregando workspace Unreal…");
  const workspace = node("div");
  const list = node("div", {className: "history-list"});
  const details = node("div");
  const refresh = node("button", {type: "button", className: "ghost"}, "Atualizar workspace e execuções");
  host.replaceChildren(
    node("h2", {}, "Unreal · Build, Automation e pacote"),
    node("p", {}, "Build, testes Automation e empacotamento usam a engine vinculada. Os resultados e logs ficam no histórico."),
    status, refresh, workspace, node("h3", {}, "Execuções recentes"), list, details,
  );

  let binding = null, project = null, runs = [], busy = false, request = 0, selectedRun = "";
  let mcpView = 0;
  let launchControls, task, target, testFilter, prerequisite, build, test, packageTarget, packageConfiguration, packageButton;
  const writable = () => !archived && binding && project?.disposable && project.engine_found;

  function canPlaytest(run) {
    const manifest = run.result?.package?.manifest;
    return writable() && !busy && !runs.some(item => ["running", "cancellation_pending"].includes(item.status))
      && run.action === "package" && run.status === "completed" && run.result?.exit_code === 0
      && manifest && typeof manifest === "object" && !Array.isArray(manifest)
      && run.uproject === binding.project_path && run.engine_version === project.engine?.version;
  }

  function eligibleBuilds() {
    const [mid, tid] = task.value ? task.value.split("/") : ["", ""];
    const selected = prerequisite.value;
    prerequisite.replaceChildren(option("Sem vínculo com build anterior", ""));
    runs.filter(run => run.action === "build" && run.status === "completed"
      && run.finished_at && run.result?.exit_code === 0 && run.target?.endsWith("Editor")
      && run.module_id === mid && run.task_id === tid
      && run.uproject === binding.project_path && run.engine_version === project.engine?.version)
      .forEach(run => prerequisite.append(option(run.id + " · " + run.target + " · " + run.finished_at, run.id)));
    if ([...prerequisite.options].some(item => item.value === selected)) prerequisite.value = selected;
  }

  function controls() {
    if (!launchControls) return;
    const active = runs.some(run => ["running", "cancellation_pending"].includes(run.status));
    launchControls.disabled = busy || !writable() || active;
    build.disabled = !(project?.targets || []).length;
    packageButton.disabled = !project?.engine?.package_available || !(project?.package_targets || []).length;
  }

  function pluginObservation(observation) {
    const compare = observation.comparison;
    const listLimit = 12;
    const group = (label, values) => {
      const title = `${label} (${values.length})`;
      if (!values.length) return node("p", {className: "muted"}, title);
      const details = node("details", {}, node("summary", {}, title),
        node("ul", {}, ...values.slice(0, listLimit).map(id => node("li", {}, node("code", {}, id)))));
      if (values.length > listLimit) details.append(node("p", {className: "muted"},
        `Exibindo ${listLimit} dos ${values.length} itens registrados. Consulte a evidência no histórico.`));
      return details;
    };
    return node("div", {},
      node("p", {}, `${observation.count} plugins habilitados observados · Editor `, node("code", {}, observation.editor_run_id)),
      node("p", {className: "muted"}, "A observação vale para esta sessão. Módulos carregados, compatibilidade e Shipping exigem validações próprias."),
      node("p", {}, "Revisão do inventário comparado ", node("code", {}, observation.inventory_revision)),
      group("Habilitados no editor", observation.enabled),
      group("Só na observação do editor", compare.observed_only),
      group("Só na estimativa do inventário", compare.estimated_only),
      group("Estimativa indeterminada", compare.indeterminate));
  }

  function renderWorkspace() {
    ++mcpView;
    workspace.replaceChildren();
    if (!binding || !project) {
      workspace.append(node("p", {className: "empty"}, "Vincule um projeto Unreal nas configurações de editores para consultar o workspace."));
      launchControls = null;
      return;
    }
    workspace.append(
      node("p", {}, "Projeto ", node("code", {}, binding.project_path)),
      node("p", {}, "Engine ", project.engine_found ? project.engine?.version || "encontrada" : "associação não encontrada"),
    );
    if (archived) workspace.append(node("p", {className: "banner info"}, "Projeto arquivado. Consulta em modo somente leitura."));
    else if (!project.disposable) workspace.append(node("p", {className: "banner info"},
      "R0 · Somente leitura. Build, Automation, pacote e playtest exigem um projeto descartável autorizado."));
    else if (!project.engine_found) workspace.append(node("p", {className: "banner warn"},
      "Confira a instalação associada ao .uproject antes de executar."));
    workspace.append(node("p", {className: "muted"},
      "Build, testes e empacotamento alteram Binaries, Intermediate e Saved. A engine executa com as permissões da sua conta."));

    task = node("select", {}, option("Sem Task", ""));
    (tasks || []).forEach(([key, title]) => task.append(option(title, key)));
    target = node("select");
    (project.targets || []).forEach(name => target.append(option(name, name)));
    if (!target.options.length) target.append(option("Nenhum target C++ declarado", ""));
    testFilter = node("input", {type: "text", maxLength: 128, placeholder: "Ex.: MinhaSuite.Smoke"});
    prerequisite = node("select");
    build = node("button", {type: "button"}, "Compilar target (UBT)");
    test = node("button", {type: "button"}, "Executar Automation");
    packageTarget = node("select");
    (project.package_targets || []).forEach(name => packageTarget.append(option(name, name)));
    if (!packageTarget.options.length) packageTarget.append(option("Nenhum target Game declarado", ""));
    packageConfiguration = node("select");
    (project.package_configurations || ["Development"]).forEach(name => packageConfiguration.append(option(name, name)));
    packageButton = node("button", {type: "button"}, "Gerar pacote Win64");
    launchControls = node("fieldset", {},
      field("Task vinculada (opcional)", task), field("Target de build · Win64 Development", target),
      build, field("Filtro de testes Automation", testFilter), field("Build Editor anterior (opcional)", prerequisite), test,
      field("Target Game do pacote · Win64", packageTarget),
      field("Configuração do pacote Win64", packageConfiguration), packageButton);
    if (!project.engine?.package_available) workspace.append(node("p", {className: "muted"},
      "Empacotamento indisponível nesta instalação. Confira as ferramentas de packaging da engine."));
    launchControls.style.border = "0";
    launchControls.style.padding = "0";
    task.onchange = eligibleBuilds;
    build.onclick = () => launch("build");
    test.onclick = () => launch("test");
    packageButton.onclick = () => launch("package");
    workspace.append(launchControls);
    eligibleBuilds();
    controls();
    renderMcpDiscovery();
  }

  function renderMcpDiscovery() {
    if (archived || !binding || !project?.disposable) return;
    const revision = binding.revision;
    const version = mcpView;
    const fresh = () => current() && mcpView === version && binding?.revision === revision;
    const port = node("input", {type: "number", min: "1024", max: "65535", step: "1", value: "8000"});
    const query = node("button", {type: "button", className: "ghost"}, "Confirmar e consultar MCP");
    const message = node("p", {role: "status", className: "muted"}, "Aguardando consulta explícita.");
    const results = node("div");
    const readTask = node("select", {}, option("Selecione uma Task", ""));
    (tasks || []).forEach(([key, title]) => readTask.append(option(title, key)));
    const parentTag = node("input", {type: "text", maxLength: 128, placeholder: "Ex.: Gameplay.Ability (opcional)"});
    const readings = {
      tags: {
        toolset: "GameplayTagsToolset.GameplayTagsToolset", label: "Gameplay Tags", action: "Consultar Gameplay Tags (ListTags)",
        consent: "Autorizar uma leitura ListTags de Gameplay Tags?", progress: "Consultando Gameplay Tags…",
        success: "Leitura registrada para a Task selecionada.",
      },
      plugins: {
        toolset: "PluginToolset.PluginToolset", label: "plugins do editor", action: "Observar plugins habilitados",
        consent: "Autorizar a observação de plugins habilitados neste editor?", progress: "Observando plugins do editor…",
        success: "Observação registrada para a Task selecionada.",
      },
    };
    for (const [kind, reading] of Object.entries(readings)) {
      reading.button = node("button", {type: "button", className: "ghost", disabled: true}, reading.action);
      reading.button.onclick = () => readTool(kind, reading);
      reading.status = node("p", {role: "status", className: "muted"});
      reading.results = node("div");
    }
    let discovery = null, readRequest = 0;
    const available = reading => discovery?.toolsets?.includes(reading.toolset);
    const updateControls = () => {
      for (const reading of Object.values(readings)) {
        reading.button.disabled = query.disabled || !readTask.value || !discovery?.editorRunId || !available(reading);
      }
    };
    const setBusy = busy => {
      query.disabled = port.disabled = readTask.disabled = parentTag.disabled = busy;
      updateControls();
    };
    const resetReadings = () => {
      ++readRequest;
      for (const reading of Object.values(readings)) {
        reading.results.replaceChildren();
        reading.status.textContent = !discovery ? `Consulte o MCP para conferir o toolset de ${reading.label}.`
          : !available(reading) ? `Toolset de ${reading.label} indisponível nesta descoberta.`
          : readTask.value ? "Confirme a consulta para a Task selecionada."
          : "Escolha uma Task para autorizar a consulta.";
      }
      updateControls();
    };
    const invalidateDiscovery = () => {
      discovery = null;
      results.replaceChildren();
      resetReadings();
    };
    port.oninput = () => {
      invalidateDiscovery();
      message.textContent = "Aguardando nova consulta nesta porta.";
    };
    readTask.onchange = resetReadings;
    const section = node("section", {}, node("h3", {}, "Descoberta MCP da fixture"),
      node("p", {className: "muted"}, "Primeiro abra o editor desta fixture pelo Studio. No console do editor, inicie o MCP local opcional com ",
        node("code", {}, "ModelContextProtocol.StartServer 8000"), ". Use a mesma porta abaixo."),
      field("Porta MCP local (1024 a 65535)", port), query, message, results,
      field("Task que solicita a leitura", readTask),
      node("h4", {}, "Leitura de Gameplay Tags por Task"),
      field("Tag pai (opcional)", parentTag), readings.tags.button, readings.tags.status, readings.tags.results,
      node("h4", {}, "Observação de plugins habilitados no editor"),
      readings.plugins.button, readings.plugins.status, readings.plugins.results);
    section.style.overflowWrap = "anywhere";
    workspace.append(section);
    resetReadings();
    query.onclick = async () => {
      if (query.disabled || !fresh()) return;
      const number = Number(port.value);
      if (!Number.isInteger(number) || number < 1024 || number > 65535) {
        message.textContent = "Informe uma porta inteira de 1024 a 65535.";
        port.focus();
        return;
      }
      if (!confirm("Consultar os nomes disponíveis no MCP local da fixture?\nProjeto: " + binding.project_path
        + "\nPorta: " + number + "\nO editor deve ter sido aberto pelo Studio e o servidor iniciado no console.")) return;
      setBusy(true);
      invalidateDiscovery();
      message.textContent = "Consultando descoberta MCP…";
      try {
        const response = await api("POST", base + "/mcp/discover", {revision, port: number, confirm: true});
        if (!fresh() || Number(port.value) !== number) return;
        results.append(node("p", {}, "Editor vinculado ", node("code", {}, response.editor_run_id),
          " · Protocolo ", node("code", {}, response.protocol)));
        const names = (title, values, empty) => {
          results.append(node("h4", {}, title));
          if (!values?.length) results.append(node("p", {className: "muted"}, empty));
          else results.append(node("ul", {}, ...values.map(name => node("li", {}, name))));
        };
        names("Ferramentas anunciadas", response.tools, "Nenhuma ferramenta anunciada.");
        names("Toolsets anunciados", response.toolsets,
          response.toolsets === null ? "Toolsets não informados por este servidor." : "Nenhum toolset anunciado.");
        if (response.tools_truncated) results.append(node("p", {className: "banner warn"}, "A lista de ferramentas atingiu o limite de consulta."));
        discovery = {port: number, editorRunId: response.editor_run_id, toolsets: response.toolsets};
        resetReadings();
        message.textContent = "Descoberta concluída.";
      } catch (error) {
        if (fresh() && Number(port.value) === number) message.textContent = "Não foi possível consultar o MCP. " + error.message;
      } finally {
        if (fresh()) setBusy(false);
      }
    };
    async function readTool(kind, reading) {
      if (reading.button.disabled || !fresh() || Number(port.value) !== discovery?.port) return;
      const isTagRead = kind === "tags";
      const parent = isTagRead ? parentTag.value.trim() : "";
      if (parent.length > 128 || (parent && !/^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*$/.test(parent))) {
        reading.status.textContent = "Use segmentos de letras, números, hífen ou sublinhado separados por ponto (até 128 caracteres).";
        parentTag.focus();
        return;
      }
      const taskKey = readTask.value;
      const taskTitle = (tasks || []).find(([key]) => key === taskKey)?.[1];
      const {port: number, editorRunId} = discovery;
      if (!taskTitle || !confirm(reading.consent + "\nTask: " + taskTitle
        + "\nProjeto: " + binding.project_path + "\nPorta: " + number + "\nEditor: " + editorRunId
        + (isTagRead ? "\nTag pai: " + (parent || "todas") : "") + "\nA consulta ficará registrada no histórico desta Task.")) return;
      const version = ++readRequest;
      const stillCurrent = () => fresh() && version === readRequest && Number(port.value) === number;
      const [module_id, task_id] = taskKey.split("/");
      const data = {revision, port: number, confirm: true, editor_run_id: editorRunId, module_id, task_id};
      if (isTagRead) data.parent_tag = parent;
      setBusy(true);
      reading.results.replaceChildren();
      reading.status.textContent = reading.progress;
      try {
        const response = await api("POST", base + "/mcp/" + kind, data);
        if (!stillCurrent()) return;
        if (isTagRead) {
          const read = response.result.tag_read;
          reading.results.append(node("p", {}, read.count + " tag(s) retornada(s) · Editor ", node("code", {}, read.editor_run_id)));
          if (read.tags.length) reading.results.append(node("ul", {}, ...read.tags.map(name => node("li", {}, name))));
          else reading.results.append(node("p", {className: "muted"}, "Nenhuma Gameplay Tag encontrada neste filtro."));
          if (read.truncated) reading.results.append(node("p", {className: "banner warn"}, "A lista de Gameplay Tags foi truncada pelo limite de consulta."));
        } else reading.results.append(pluginObservation(response.result.plugin_observation));
        runs = [response, ...runs.filter(run => run.id !== response.id)];
        renderList();
        reading.results.append(node("a", {href: historyLink(pid, stage, "run", response.id)},
          isTagRead ? "Abrir histórico desta leitura" : "Abrir histórico desta observação"));
        reading.status.textContent = reading.success;
      } catch (error) {
        if (stillCurrent()) reading.status.textContent = `Não foi possível consultar ${reading.label}. ${error.message}`;
      } finally {
        if (fresh()) setBusy(false);
      }
    }
  }

  function renderList() {
    list.replaceChildren();
    if (!runs.length) list.append(node("p", {className: "empty"}, "Nenhuma execução Unreal registrada."));
    [...runs].sort((a, b) => String(b.started_at).localeCompare(String(a.started_at))).slice(0, 30).forEach(run => {
      const open = node("button", {type: "button", className: "ghost small"}, "Abrir detalhes");
      open.onclick = () => loadDetails(run.id);
      list.append(node("article", {className: "card"},
        node("strong", {}, actionName(run.action, run.configuration)),
        node("p", {}, (statusNames.get(run.status) || run.status) + " · " + run.started_at),
        node("code", {}, run.id), node("div", {className: "actions"}, open,
          node("a", {href: historyLink(pid, stage, "run", run.id)}, "Histórico, evidências e revisões"))));
    });
  }

  async function loadDetails(id) {
    selectedRun = id;
    details.replaceChildren(node("p", {role: "status"}, "Carregando execução…"));
    try {
      const run = await api("GET", base + "/runs/" + encodeURIComponent(id));
      if (!current() || selectedRun !== id) return;
      const tagRead = run.result?.tag_read;
      const observation = run.result?.plugin_observation;
      const output = tagRead || observation ? null : (run.finished_at ? run.result : run.live);
      const panel = node("section", {className: "card"},
        node("h3", {}, actionName(run.action, run.configuration) + " · " + run.id),
        node("p", {}, statusNames.get(run.status) || run.status),
        node("p", {}, "Início " + run.started_at + " · Término " + (run.finished_at || "pendente")));
      panel.style.overflowWrap = "anywhere";
      if (run.target) panel.append(node("p", {}, "Target " + run.target + " · " + run.configuration));
      if (run.test_filter) panel.append(node("p", {}, "Filtro " + run.test_filter));
      if (run.result) {
        if (run.result.code === "toolset_registry_cook") panel.append(node("p", {className: "banner warn"},
          "O cook tentou incluir assets do ToolsetRegistry. Confira as dependências do jogo e use uma fixture de distribuição com o perfil de IA desabilitado."));
        if (tagRead) {
          panel.append(node("p", {}, tagRead.count + " tag(s) retornada(s) · Tag pai " + (tagRead.parent_tag || "todas")),
            node("p", {}, "Editor ", node("code", {}, tagRead.editor_run_id)));
        } else if (observation) {
          panel.append(pluginObservation(observation));
        } else if (run.finished_at) {
          panel.append(node("p", {}, "Resultado " + run.result.code + " · Saída " + (run.result.exit_code ?? "indisponível")));
        }
        if (run.result.automation) {
          const report = run.result.automation;
          panel.append(node("p", {}, "Relatório Automation · " + report.total + " teste(s), "
            + report.succeeded + " sucesso(s), " + report.failed + " falha(s), "
            + report.not_run + " não executado(s)"));
        }
        if (run.result.build_prerequisite) panel.append(node("p", {}, "Build vinculado " + run.result.build_prerequisite.id));
        if (run.result.package_prerequisite) {
          const source = run.result.package_prerequisite;
          panel.append(node("p", {}, "Pacote de origem ", node("code", {}, source.id)),
            node("p", {}, "SHA-256 do executável ", node("code", {}, source.sha256)),
            node("p", {}, "SHA-256 do manifesto ", node("code", {}, source.manifest_sha256)));
        }
        if (run.result.log) panel.append(node("p", {}, "Log registrado · SHA-256 ",
          node("code", {}, run.result.log.sha256), " · " + run.result.log.bytes + " bytes"));
        else if (run.action === "playtest" && run.configuration === "Shipping") {
          panel.append(node("p", {className: "muted"}, "Este pacote Shipping não gerou log. Registre outras evidências no histórico."));
        }
        if (run.result.package) {
          const artifact = run.result.package;
          panel.append(node("h4", {}, "Artefato do pacote"),
            node("p", {}, "Arquivo ", node("code", {}, artifact.path)),
            node("p", {}, "Plataforma " + artifact.platform + " · " + artifact.bytes + " bytes"),
            node("p", {}, "SHA-256 ", node("code", {}, artifact.sha256)),
            node("p", {}, "Contêineres de conteúdo cozido ", node("code", {},
              JSON.stringify(artifact.cooked_containers))));
          if (run.action === "package" && run.status === "completed" && run.result.exit_code === 0 && !artifact.manifest) {
            panel.append(node("p", {className: "muted"}, "Gere outro pacote para registrar o manifesto e habilitar o playtest."));
          }
        }
      }
      panel.append(node("p", {className: "muted"},
        run.action === "playtest" ? "Registre sua avaliação no histórico compartilhado. Esta sessão de playtest aguarda revisão humana."
          : "O resultado descreve esta execução e os testes relatados. Aceite humano e gameplay seguem registrados separadamente."));
      if (output) {
        if (output.truncated) panel.append(node("p", {className: "banner warn"}, "Saída truncada pelo limite de captura."));
        [["Saída padrão", output.stdout], ["Saída de erros", output.stderr]].forEach(([label, text]) => {
          const pre = node("pre", {}, text || "Nenhuma saída capturada.");
          pre.style.whiteSpace = "pre-wrap";
          pre.style.overflowWrap = "anywhere";
          pre.style.maxHeight = "20rem";
          pre.style.overflow = "auto";
          panel.append(node("details", {}, node("summary", {}, label + (run.finished_at ? "" : " · parcial")), pre));
        });
      }
      const update = node("button", {type: "button", className: "ghost"}, "Atualizar detalhes");
      update.onclick = () => loadDetails(id);
      panel.append(update);
      if (canPlaytest(run)) {
        const playtest = node("button", {type: "button"}, "Abrir pacote para playtest");
        playtest.onclick = () => launchPlaytest(run, playtest);
        panel.append(playtest);
      }
      if (run.status === "running") {
        const stop = node("button", {type: "button", className: "danger", disabled: busy}, "Solicitar encerramento");
        stop.onclick = () => cancel(id, stop);
        panel.append(stop);
      }
      panel.append(node("p", {}, node("a", {href: historyLink(pid, stage, "run", id)}, "Abrir histórico compartilhado")));
      details.replaceChildren(panel);
    } catch (error) {
      if (current() && selectedRun === id) details.replaceChildren(node("p", {role: "alert", className: "banner danger"},
        "Não foi possível consultar a execução. " + error.message));
    }
  }

  async function launchPlaytest(run, button) {
    if (!current() || !canPlaytest(run)) return;
    const taskKey = run.module_id && run.task_id ? run.module_id + "/" + run.task_id : "";
    const taskName = taskKey ? (tasks || []).find(([key]) => key === taskKey)?.[1] || taskKey : "Sem Task";
    if (!confirm("Abrir pacote para playtest?\nPacote: " + run.result.package.path
      + "\nExecução de origem: " + run.id + "\nTask herdada: " + taskName
      + "\nO pacote será executado com as permissões locais desta conta. A avaliação será registrada por revisão humana.")) return;
    busy = button.disabled = true;
    controls();
    status.textContent = "Solicitando início do playtest…";
    let recorded = false;
    try {
      const created = await api("POST", base + "/run", {
        action: "playtest", revision: binding.revision, package_run_id: run.id, confirm: true,
      });
      if (!current()) return;
      selectedRun = created.id;
      recorded = true;
    } catch (error) {
      if (current()) status.textContent = "Não foi possível iniciar o playtest. " + error.message;
    } finally {
      busy = button.disabled = false;
      controls();
    }
    if (current() && recorded) await reload();
  }

  async function reload(initial = false) {
    if (busy) return;
    const version = ++request;
    refresh.disabled = true;
    try {
      const [snapshot, history] = await Promise.all([
        api("GET", base + "/workspace"), api("GET", base + "/runs"),
      ]);
      if (!current() || request !== version) return;
      const changed = binding?.revision !== snapshot.binding?.revision
        || project?.disposable !== snapshot.project?.disposable
        || project?.engine_found !== snapshot.project?.engine_found
        || project?.engine?.package_available !== snapshot.project?.engine?.package_available
        || JSON.stringify(project?.package_targets) !== JSON.stringify(snapshot.project?.package_targets)
        || JSON.stringify(project?.package_configurations) !== JSON.stringify(snapshot.project?.package_configurations);
      binding = snapshot.binding;
      project = snapshot.project;
      runs = history.runs;
      if (initial || changed) renderWorkspace();
      else if (launchControls) { eligibleBuilds(); controls(); }
      renderList();
      status.textContent = "Workspace e histórico atualizados.";
      if (selectedRun) await loadDetails(selectedRun);
    } catch (error) {
      if (current()) status.textContent = "Não foi possível atualizar. " + error.message;
    } finally {
      refresh.disabled = false;
    }
  }

  async function launch(action) {
    if (busy || !current() || !writable() || launchControls.disabled) return;
    if (action === "build" && !target.value) return;
    if (action === "package" && (packageButton.disabled || !packageTarget.value || !packageConfiguration.value)) return;
    const configuration = action === "package" ? packageConfiguration.value : undefined;
    const filter = testFilter.value.trim();
    if (action === "test" && !filter) {
      status.textContent = "Informe o filtro de testes Automation.";
      testFilter.focus();
      return;
    }
    if (!confirm(actionName(action, configuration) + "?\nProjeto: "
      + binding.project_path + "\nEngine: " + (project.engine?.root || binding.executable)
      + (action === "package" ? "\nTarget: " + packageTarget.value + " · Win64" : "")
      + "\nEsta ação escreve no projeto descartável e executa código com as permissões da sua conta.")) return;
    const [module_id, task_id] = task.value ? task.value.split("/") : ["", ""];
    const body = {revision: binding.revision, confirm: true, action, module_id, task_id};
    if (action === "package") {
      body.target = packageTarget.value;
      body.configuration = configuration;
    } else if (action === "build") body.target = target.value;
    else {
      body.test_filter = filter;
      if (prerequisite.value) body.build_run_id = prerequisite.value;
    }
    busy = true;
    controls();
    status.textContent = "Solicitando início…";
    let recorded = false;
    try {
      const run = await api("POST", base + "/run", body);
      if (!current()) return;
      selectedRun = run.id;
      recorded = true;
      status.textContent = "Solicitação registrada. Consulte o estado e a saída nos detalhes.";
    } catch (error) {
      if (current()) status.textContent = "Não foi possível iniciar. " + error.message;
    } finally {
      busy = false;
      controls();
    }
    if (current() && recorded) await reload();
  }

  async function cancel(id, button) {
    if (busy || !current()) return;
    if (!confirm("Solicitar encerramento desta execução Unreal? A compilação, os testes, o empacotamento ou o playtest serão interrompidos.")) return;
    busy = button.disabled = true;
    controls();
    let requested = false;
    try {
      await api("POST", base + "/cancel/" + encodeURIComponent(id), {confirm: true});
      requested = true;
      if (current()) status.textContent = "Encerramento solicitado. Atualize o estado para conferir o resultado.";
    } catch (error) {
      if (current()) status.textContent = "Não foi possível solicitar o encerramento. " + error.message;
    } finally {
      busy = button.disabled = false;
      controls();
    }
    if (current() && requested) await reload();
  }

  refresh.onclick = () => reload();
  await reload(true);
};
