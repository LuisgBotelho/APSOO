# Sistema Web de Inscrições para Eventos Acadêmicos

Projeto de APSOO em Python. A aplicação web permite criar eventos, configurar lotes e workshops, realizar inscrições, registrar transferências externas para conferência pela organização, emitir credenciais digitais e validar check-in.

## Estrutura

- src/domain: entidades, regras, exceções, políticas e interfaces.
- src/application: casos de uso.
- src/infrastructure: repositórios SQLite e autenticação.
- src/presentation: aplicação FastAPI e templates HTML.
- tests: testes automatizados.
- data: banco SQLite criado na primeira execução.

## Requisitos

- Python 3.9 ou mais recente.
- Dependências listadas em requirements.txt.

## Instalação e execução (PowerShell)

Abra o terminal na pasta do projeto e execute:

    py -m venv .venv
    .\.venv\Scripts\Activate.ps1
    python -m pip install -r requirements.txt
    $env:APP_ADMIN_PASSWORD = "Use-uma-senha-forte-com-12-ou-mais"
    python -m uvicorn src.presentation.app:app --reload

A primeira execução cria a conta do organizador admin@eventos.local, usando a senha definida em APP_ADMIN_PASSWORD. Não há senha padrão gravada no código. Para manter o acesso após fechar o terminal, configure a variável de ambiente no perfil do Windows; não a coloque no repositório.

Acesse http://127.0.0.1:8000. Crie uma conta de participante na página Criar conta. Entre como organizador para criar um evento, configurar lotes e workshops. A documentação automática da API fica em /docs.

O banco é criado em data/eventos.sqlite3. Para escolher outro local, defina APP_DATABASE_PATH antes de iniciar o servidor. Os repositórios usam SQLite persistente e as mudanças críticas de vagas são executadas em transação.

## Perfis e segurança

- Participantes criam contas com e-mail e senha de pelo menos 12 caracteres.
- Senhas são armazenadas com PBKDF2 e salt individual.
- Sessões usam tokens aleatórios mantidos no servidor; o navegador recebe somente o token opaco em cookie HttpOnly.
- Apenas organizadores podem criar eventos, administrar inscrições e fazer check-in.
- Participantes só podem pagar ou cancelar as próprias inscrições.
- O envio de formulários de outra origem é rejeitado.

As contas de demonstração não têm credenciais padrão. Defina APP_ADMIN_PASSWORD para inicializar o primeiro organizador.

## Regras implementadas

1. O próximo lote abre pelo esgotamento ou encerramento previsto do anterior, o que acontecer primeiro. As janelas previstas são consecutivas. Vagas liberadas retornam ao lote original enquanto seu prazo estiver aberto.
2. Há uma inscrição ativa por participante e evento; workshops sobrepostos também são recusados entre inscrições de eventos diferentes na mesma data.
3. Cancelamento confirmado com pelo menos 48 horas de antecedência gera devolução pendente. O organizador só registra ESTORNADO depois de efetuar a transferência externa e informar sua referência. Com menos de 48 horas não há reembolso; o cancelamento libera vagas. Após o início do evento não é permitido cancelar.
4. A reserva vale por até 30 minutos, limitada pelo início do evento. Informar uma referência não confirma o recebimento: a organização deve conferi-lo antes do vencimento. Após esse limite, a reserva expira e libera vagas; recebimento conferido tardiamente gera devolução pendente, sem credencial.
5. Check-in exige inscrição confirmada, data do evento e credencial ainda não utilizada.
6. Descontos não acumulam; aplica-se a maior política elegível (estudante ou combo).

O organizador configura os dados do recebedor ao criar o evento. O participante transfere pelo meio indicado e informa referência e valor em Minhas inscrições. O organizador confere seu extrato e confirma ou rejeita o registro no painel Inscrições. O sistema registra essas operações manuais e seus responsáveis; não movimenta dinheiro. Inscrições gratuitas são confirmadas diretamente.

## Testes

    python -m pytest -q

Os testes cobrem transições de inscrição, limites de lote, conflito de workshops, expiração, desconto, cancelamento, check-in, persistência e autenticação.
