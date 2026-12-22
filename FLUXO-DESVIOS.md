# Fluxo normal do Studio — parte A

## Registro da suíte

Nesta base o verificador fica em `verify_alpha.py` na raiz. A chave `desktop_flow` registra
`tests/p05/test_desktop_flow.py` no mesmo grupo da janela. O arquivo `tools/verify_alpha.py`
mencionado na missão não existe. Para executar só a suíte nova com a bancada do projeto,
use um TEMP descartável fora do checkout e execute na raiz

```powershell
python -B -c "import verify_alpha as v; raise SystemExit(0 if v.run_check('desktop_flow') else 1)"
```

## Integração com a janela

O contrato deixa em aberto como associar a prévia à aplicação. A janela usa a própria rota
da operação duas vezes. O servidor fornece `action` e `subject_digest` na primeira resposta.

1. Consulte `GET /api/setup`. Use o `ref` da lista da janela atual. Não persista a referência.
2. Para vincular uma conta, envie `POST /api/setup/accounts/adopt` com `{ref,name}`.
   A prévia consulta o status oficial do perfil escolhido e mostra o plano disponível.
   Para política, use o corpo de prévia já aceito por `POST /api/headless/development-policy`.
   Para aceite, envie `{decision:"accept",confirm:true}` à rota de revisão correspondente.
3. Envie somente `{action,subject_digest}` a `POST /api/consents`. Consulte
   `GET /api/consents/<id>` enquanto o estado for `pending`. A consulta nunca executa a operação.
   A confirmação vence 90 segundos após a prévia. Em recusa ou expiração, gere outra prévia.
4. Após `approved`, repita a operação com os mesmos dados. A política exige também
   `confirm:true` e a `revision` da prévia. É possível enviar `consent_id` para selecionar
   explicitamente a confirmação. Sem ele, só uma confirmação aprovada da mesma janela,
   operação e conteúdo revalidado pode ser consumida. O aceite administrativo continua
   exigindo a revisão técnica. O servidor consome a aprovação uma vez, antes de gravar.
   Se a execução da operação falhar, confira o estado e gere outra prévia.

O Bearer do terminal continua independente. Um verificador anterior permanece intacto.
O primeiro início automático cria uma geração própria sem entregar um Bearer.
Enquanto houver perfis externos, só o arquivo de contas usa o envelope v3. O leitor anterior
recusa a versão incompatível. Contas locais mantêm os campos existentes. Remover o último
vínculo externo devolve o cadastro ao formato v2.

## Limites de confiança

O cookie de sessão é instalado pelo controle WebView2 no processo da janela. O servidor
escuta em loopback e exige o Host com a porta da instância, a origem da janela nas mutações
com cookie e uma aprovação nativa para as operações protegidas. O diálogo modal só substitui
o Windows Hello quando o dispositivo, a configuração ou a interface estão indisponíveis.
Recusa, cancelamento e tempo esgotado encerram a tentativa.

Processos com os mesmos privilégios do usuário Windows podem manipular arquivos, inspecionar
memória ou automatizar janelas. O diálogo modal não comprova identidade biométrica.
A reserva por pasta coordena instâncias do Studio. Um CLI aberto diretamente fora do Studio
não participa dessa reserva. O Studio ignora perfis redirecionados e pastas antigas cujo
agente não possa ser identificado com segurança pelos nomes das entradas.
