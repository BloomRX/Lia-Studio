# C3a — Registro de ciclo de vida do Lia Studio

A fatia recebe um índice substituto sob o claim e L1. Ela não se liga ao
servidor nem executa exclusões. As fixtures simulam os dados de T5.

## Contrato de recuperação

- O registro e a referência D13 usam `schema_version: 2` e
  `deleted: {pid: {"seq": n}}`. O número guarda a primeira evidência conhecida.
  A leitura legada reconhece `state=deleted`, `was_deleted` e tombstone `done`.
  Cada evidência vale independentemente da sequência e da fonte escolhida por
  `decide_recovery`, inclusive no registro pendente e no `.bak`.
- `attach` devolve os dados confirmados e, quando necessário, a lista ordenada
  `indexed_after_delete`. Essa lista é transitória. Um PID terminal fica
  `deleted`, sem pendência nem projeção. A C3c tratará a entrada no índice.
  A referência não recebe caminhos de tombstones. No registro, prevalece a
  fase mais avançada e `blocked` continua exigindo intervenção manual.
- Cada nova versão física recebe o máximo das sequências válidas mais um.
  P1 guarda também `base_seq` e o hash dos bytes anteriores. A recuperação
  compara essa base com a referência para decidir se retoma a operação.
  P2 projeta o índice quando necessário. P3 confirma com nova sequência e
  grava o recibo. P4 publica o hash e a sequência de P3. Repor uma cópia
  ausente de uma versão já confirmada conserva sua sequência.
- `mark_deleted(data, pid)` devolve uma cópia na sequência fornecida e não
  executa E/S. A C3c ficará responsável por T0–T5 reais e pela trava de escrita.
- **Limite I6 da emenda.** Quando nenhuma fonte legível preserva a exclusão,
  por exemplo após restaurar as três fontes para antes de T5, não é possível
  distingui-la de um projeto nunca excluído. Referência corrompida recusa a abertura.

## Identidade de projeto

A ARQ P0.5 v4, §§5.6–5.8, mantém o estado por PID e não especifica uma
reserva permanente dos identificadores excluídos. A garantia G4 de não
reutilização trata de mensagens (§5.10). Na base C0, `Storage.create_project`
sorteia `uuid.uuid4().hex[:12]` e resolve colisões de pasta. A exclusão retira
a entrada do índice. Não há consulta aos PIDs terminais na criação, logo
uma colisão é possível. **A C3c deve alocar outro PID** se o sorteado já
constar do índice ou de `deleted`, mesmo para um projeto com o mesmo nome.
Trocar a linhagem não libera um PID excluído.

## Execução na bancada C0

Na raiz do repositório, com o Python 3.11.0 do ambiente oficial, rode um
comando por vez. A C0 cria e remove temporários fora do checkout.

```powershell
python -B -X utf8 tests/p05/c3a/test_registry.py -v
python -B -X utf8 tests/p05/c3a/test_crashes.py
python -B -X utf8 tests/p05/c3a/mutants.py
```

O primeiro comando cobre o oráculo literal de 280 linhas em `oracle.py`,
as regras de recuperação e as 375 combinações da I5. A variante legada mais
nova do registro e do backup carrega `was_deleted`. Há 267 combinações com
evidência e 108 no limite I6. O segundo comando separa queda e recuperação
em processos distintos nos pontos `before_rename`, `after_rename` e P1–P4.
O terceiro exige o controle positivo e a falha específica de cada um dos
26 mutantes v4. Erros de execução não contam como mutantes mortos.
