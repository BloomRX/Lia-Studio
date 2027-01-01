# Política de autonomia e recuperação (Lia)

Decisão do operador (31/12/2026): **a autonomia é requisito de produção**. Operação administrativa rotineira não pode exigir aprovação humana, principalmente de madrugada. Vale para Lia Conductor, Lia Studio e Agent Hub.

## Princípios
1. **Falha recuperável nunca vira bloqueio global.** O problema fica na missão ou na conta que falhou; o resto da fila continua.
2. **Consumo desconhecido é cobrado, não ignorado nem esperado.** Debita-se um valor conservador, dentro dos tetos já autorizados.
3. **Medido, revisado e estimado ficam separados** (`reported`, `reviewed_debits`, `estimated_debits`). O registro original não é reescrito.
4. **Recuperação é limitada e auditada:** número máximo de novas tentativas, cada ação vira evento com quem a autorizou.
5. **Limites de segurança não se afrouxam para recuperar:** MXC, tetos de tokens, validade das autorizações e revogação continuam.

## Implementação no Conductor
Bloco opcional em `conductor.json` (sem ele, o comportamento antigo de falhar fechado é mantido):

```json
"resilience": {"retries": 1, "breaker_failures": 3, "breaker_hours": 6,
               "floor_tokens": 100000, "authorized_by": "operador, pedido em chat de 31/12/2026"}
```

| Campo | Efeito |
|---|---|
| `floor_tokens` | Débito mínimo de uma tentativa sem consumo. Cobra-se o maior entre ele, a estimativa da rota e a maior missão medida do projeto |
| `retries` | Quantas vezes uma missão que morreu sem entregar (`-r1`, `-r2`) é refeita, só após a limpeza comprovada |
| `breaker_failures` / `breaker_hours` | Conta com esse número de falhas de infraestrutura na janela fica de fora; as outras seguem |

- Eventos: `budget_estimated`, `auto_retry`, `retry_blocked`.
- Uma revisão assinada substitui a estimativa; é opcional (`aprovar_debitos.py` no Lia Conductor).
- Cadastrar assinantes não invalida mais autorizações locais já emitidas.

## Continua exigindo o operador
Orçamento esgotado, mudança de rota/conta/sandbox de uma missão já autorizada, login de conta e qualquer ampliação de limite de segurança.

## Para Studio e Agent Hub
Qualquer fila, runtime ou distribuidor novo segue os cinco princípios: isolar por unidade de trabalho, ter padrão conservador quando faltar dado, limitar a recuperação, registrar tudo e só escalar ao humano o que muda limite ou segurança.
