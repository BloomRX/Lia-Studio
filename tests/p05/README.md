# Bancada P0.5

Execute `python tests/p05/test_sandbox.py -v` para os controles de isolamento.
Use `python verify_alpha.py --part N` com N de 1 a 10, uma parte por chamada,
em sequência. A parte 1 inclui os autotestes. O executor exige um temporário
fora do checkout e cria uma raiz por checagem. O marcador só vale enquanto
o executor mantém a trava. O bootstrap instala as proteções antes de liberar
o primeiro import de `app`. A bancada observa testes de confiança em Python.

Para comparar os logs externos do coordenador, execute
`python tests/p05/skips.py BASE ATUAL`. Cada pasta deve conter `part1.txt` até
`part10.txt`, em UTF-8, com stdout e stderr completos. O comparador soma os
testes pulados nos resumos de unittest e Node e confere a sequência dos gates.
Não grava arquivos. A coluna `skipped_lines` não é uma contagem de testes.

## Contrato dos controles históricos de CA-1

`python tests/p05/history.py` executa os sete casos em ambas as revisões.
Para repetir só um, use `python tests/p05/history.py --revision 80e9b54 --case B1`.
Também é aceita a revisão `bef100b`. Os SHAs completos estão em `bench.HISTORY`.
Cada par recebe seu próprio processo e uma extração temporária de `app/` do
objeto Git local. O runner confere a revisão do ZIP e o caminho do servidor.
O Node recebe o JavaScript daquela extração, DOM mínimo e fetch controlado.
Não há checkout, instalação nem dependência de um serviço real.

O comando retorna 0 quando todos os recortes selecionados observam a falha
histórica específica. Erro de execução, revisão ausente ou falha de reprodução
retornam código diferente de zero. Um RED histórico não aprova a nova fatia.

| Caso | Observação que reproduz a falha no legado | Cobertura a completar na fatia funcional |
| --- | --- | --- |
| B1 | Pausar o probe HTTP, arquivar e soltar. Verificar transmissão indevida ou 409 sem confirmação de não transmissão. | C5a verifica também o envelope, a ordem de cancelamento e os bytes do projeto. |
| B7 | Reter o POST no proxy, confirmar ausência da rota de reserva e observar o envio tardio. | C5b reserva a mensagem, faz fence de k=1, repete com reinício e exige 409 e zero recebimentos. |
| B10 | Arquivar sem os cabeçalhos e sem Origin retorna 200. | C4b exige 428, compara tokens no mesmo segundo e cobre CAS e replay igual e divergente. |
| B12 | Restaurar o backup ativo do índice corrompido reativa o projeto. | C3c cobre restauração conjunta, escritor antigo, divergência e nova linhagem. |
| U1 | Duas abas em vm. O GET de seq 4 monta o compositor após arquivamento de seq 5. | C6a verifica o store e a invalidação entre abas. |
| U3 | Digitar Y antes do 409 preserva Y, mas X fica sem `not_sent`. | C6a verifica a mensagem por ID e as opções de nova tentativa. |
| U9 | Após a queda do POST, o cliente nem consulta o GET preparado para 404 e não faz fence. | C6a exercita a consulta, o 404 e o fence efetivos. |

Ao ampliar os casos, mantenha o controle histórico no protocolo da revisão
e a asserção positiva no gate da fatia. As provas deliberadas de descendente
vivo identificam o Job específico antes de esperar e exigem a detecção e
a limpeza dessa árvore. Os demais Jobs falham ao detectar um órfão.
