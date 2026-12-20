# OffshoreBank

MVP demonstrativo de uma interface bancária, com frontend HTML/CSS/JavaScript, API Python e persistência SQLite local.

## Executar

```bash
python3 server.py
```

Acesse `http://127.0.0.1:4173`. O servidor escuta apenas no loopback por padrão. O banco de dados é criado em `data/offshorebank.sqlite3`; defina `OFFSHOREBANK_DB` para usar outro caminho.

Crie uma conta com e-mail e senha de pelo menos 12 caracteres. Cada conta recebe um crédito inicial fictício de R$ 5.000,00. Transferências, pagamentos e recargas são lançamentos locais de demonstração, limitados a R$ 2.500,00 por operação e R$ 5.000,00 por dia.

O menu inclui páginas demonstrativas de cartão, histórico com busca e filtros, pagamentos, perfil, configurações e suporte. Bloquear o cartão altera apenas seu estado local. Chamados de suporte são guardados no SQLite local, com limite de cinco por conta ao dia; não são enviados nem respondidos por uma equipe.

## Limites importantes

Este projeto não é um banco nem está pronto para produção: não integra PIX, bancos, cartões, boletos, investimentos ou qualquer rede de pagamentos, e não movimenta dinheiro real. O saldo demonstrativo não tem valor monetário. KYC, emissão de cartões, antifraude, notificações, atendimento real e obrigações legais/regulatórias exigem serviços, licenças e processos externos e não são simulados como se estivessem ativos. Não use dados pessoais ou financeiros reais.

O servidor inclui autenticação com hash de senha, cookie de sessão `HttpOnly`/`SameSite`, token CSRF, validação de origem, limite simples de tentativas de login e proteção transacional do saldo. Isso é uma base educacional local, não uma certificação ou garantia de adequação para produção. Para uso por HTTPS, defina `OFFSHOREBANK_SECURE_COOKIE=1` atrás de um servidor TLS confiável; não exponha diretamente este servidor à internet.

## Testes

```bash
python3 -m unittest discover -s tests
node --check script.js
```