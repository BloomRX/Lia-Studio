// Fixture local para homologa_janela.py. Não inicia processos nem usa rede.
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;

static class CodexFixture {
    static readonly JavaScriptSerializer Json = new JavaScriptSerializer();
    static readonly string[] Config = {
        "-c", "cli_auth_credentials_store=\"file\"", "-c", "forced_login_method=\"chatgpt\"",
        "-c", "model_provider=\"openai\"", "-c", "check_for_update_on_startup=false"
    };

    static void Require(bool valid) {
        if (!valid) throw new InvalidOperationException();
    }

    static void Emit(object value) {
        Console.WriteLine(Json.Serialize(value));
        Console.Out.Flush();
    }

    static void Status() {
        long reset = (long)(DateTime.UtcNow - new DateTime(1970, 1, 1)).TotalSeconds + 3600;
        var answers = new Dictionary<string, object> {
            {"initialize", new {userAgent="fixture"}},
            {"account/read", new {requiresOpenaiAuth=true, account=new {
                type="chatgpt", email="teste@example.invalid", planType="plus"}}},
            {"model/list", new {data=new[] {new {model="fixture", isDefault=true}}}},
            {"account/rateLimits/read", new {rateLimits=new {
                primary=new {usedPercent=10, windowDurationMins=300, resetsAt=reset},
                secondary=new {usedPercent=20, windowDurationMins=10080, resetsAt=reset}}}}
        };
        string line;
        while ((line = Console.ReadLine()) != null) {
            var request = Json.Deserialize<Dictionary<string,object>>(line);
            string method = (string)request["method"];
            if (method == "initialized") continue;
            Emit(new {id=request["id"], result=answers[method]});
        }
    }

    static void Execute(string root, string cwd, string[] args) {
        string mode = args[args.Length-2];
        string prompt = args.Last();
        var expected = new List<string> {
            "exec", "--json", "--ignore-user-config", "--ignore-rules",
            "-c", "approval_policy=\"never\"", "-c", "windows.sandbox=\"unelevated\"",
            "-c", "sandbox_mode=\"" + mode + "\"", "-c", "service_tier=\"default\""
        };
        if (args.Contains("-m")) expected.AddRange(new[] {"-m", "fixture"});
        expected.AddRange(new[] {"-C", cwd, "-s", mode, prompt});
        Require(args.SequenceEqual(expected));
        string answer;
        if (mode == "read-only") {
            Require(cwd == Path.Combine(root, "home", "Documents", "Projetos Lia", "Atlas"));
            if (prompt.Contains("Como Principal, proponha uma tarefa.") &&
                prompt.EndsWith("\nAguarde o cancelamento de teste", StringComparison.Ordinal)) {
                Thread.Sleep(60000);
                throw new InvalidOperationException(); // Só o cancelamento supervisionado encerra a etapa com sucesso.
            }
            if (prompt.Contains("Como Principal, proponha uma tarefa.") && prompt.Contains("Escreva o guia de teste")) {
                var ids = Regex.Matches(prompt, "\"account_id\": \"([a-f0-9]{32})\"");
                Require(ids.Count == 1);
                answer = Json.Serialize(new {agent="codex", account_id=ids[0].Groups[1].Value,
                    objective="Criar guia.md", mode="edit", paths=new[] {"guia.md"}, verify="Conferir o titulo do guia."});
            } else {
                Require(prompt.Contains("Conversa em modo leitura.") && prompt.Contains("Vamos preparar um guia"));
                answer = "Podemos montar o guia.";
            }
        } else {
            var dir = new DirectoryInfo(cwd);
            Require(mode == "workspace-write" && prompt.Contains("Criar guia.md") &&
                    Regex.IsMatch(dir.Name, "^[0-9a-f]{12}$") && dir.Parent.Name == "agent_worktrees" &&
                    dir.Parent.Parent.Parent.FullName == Path.Combine(root, "store"));
            for (var item = dir; item.FullName != root; item = item.Parent)
                Require((item.Attributes & FileAttributes.ReparsePoint) == 0);
            Thread.Sleep(2200); // Deixa o andamento observável pelo Chat.
            using (var file = new FileStream("guia.md", FileMode.CreateNew, FileAccess.Write)) {
                var bytes = Encoding.ASCII.GetBytes("# Atlas\n");
                file.Write(bytes, 0, bytes.Length);
            }
            answer = "Guia criado.";
        }
        Emit(new {type="thread.started", thread_id="fixture"});
        Emit(new {type="item.completed", item=new {type="agent_message", text=answer}});
        Emit(new {type="turn.completed"});
    }

    static int Main(string[] args) {
        try {
            string root = Directory.GetParent(AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\')).FullName;
            string cwd = Environment.CurrentDirectory;
            Require(File.Exists(Path.Combine(root, "bancada")) &&
                    Environment.GetEnvironmentVariable("USERPROFILE") == Path.Combine(root, "home"));
            if (args.SequenceEqual(new[] {"--version"})) {
                Console.WriteLine("codex-cli 0.170.0");
                return 0;
            }
            var profile = Path.Combine(root, "local", "LiaStudio", "AgentProfiles", new string('a',24), new string('b',32));
            Require(Environment.GetEnvironmentVariable("CODEX_HOME") == profile &&
                    args.Take(Config.Length).SequenceEqual(Config));
            var command = args.Skip(Config.Length).ToArray();
            if (command.SequenceEqual(new[] {"app-server", "--listen", "stdio://"})) {
                Require(cwd == profile);
                Status();
            } else Execute(root, cwd, command);
            return 0;
        } catch { return 2; }
    }
}
