# LiveHost

**Monitor do servidor em tempo real, instalado com um comando.** Relógios de CPU, memória, disco, internet e latência, e quanto de RAM e CPU cada aplicação está usando *agora*.

Sem histórico, sem banco de dados, sem agentes, sem dependências: um único arquivo Python que lê o `/proc` e transmite para o seu navegador.

🇺🇸 [Read in English](README.md)

![Painel do LiveHost: relógios de CPU, memória, disco, internet e latência acima de uma tabela com a RAM e a CPU de cada aplicação](docs/screenshot.png)

<sub>Imagem com dados de exemplo.</sub>

## O que mostra

- **5 relógios ao vivo** com ponteiro mecânico: CPU, RAM, espaço em disco (livre e total, somando todas as partições e ficando vermelho se alguma estiver quase cheia), tráfego de internet (↓/↑) e latência do *seu navegador* até o servidor.
- **RAM e CPU de cada aplicação**, agrupadas por serviço do systemd e por container Docker. A memória é a **PSS**: a memória compartilhada é dividida entre os processos que a usam, então nada é contado duas vezes (diferente da coluna RES do `top`/`htop`).
- Os serviços do próprio Linux (ssh, cron, systemd-*…) ficam juntos numa linha *Sistema*, para a tabela mostrar **as suas** aplicações.
- **Leve: consome em torno de 10 a 15 MB de RAM.** Só coleta enquanto alguma página está aberta: sem ninguém olhando, não usa CPU; com a página aberta, cerca de 10 % de um núcleo (1 leitura por segundo).
- Login com senha guardada como hash (PBKDF2), bloqueio de 5 minutos após 10 senhas erradas diferentes (as falhas aparecem em `sudo livehost logs`), HTTPS com nginx + Let's Encrypt configurado pelo instalador.
- Interface em português e inglês (segue o idioma do navegador). Funciona no celular.

## Instalação

No servidor (Ubuntu, Debian, Fedora, RHEL/Alma/Rocky, qualquer Linux com systemd e Python 3.8+):

```bash
curl -fsSL https://raw.githubusercontent.com/adrianocarllos/livehost/main/install.sh | sudo bash
```

O instalador pergunta:

| Pergunta | Padrão | Observação |
|---|---|---|
| Como vai acessar? | 1 | **1** seu domínio com HTTPS (instala/usa nginx + certbot) · **2** `http://IP_DO_SERVIDOR:PORTA` · **3** só local / seu próprio proxy |
| Domínio | – | opção 1. Crie antes no DNS um registro **A** apontando para o servidor |
| E-mail | – | opção 1, opcional: avisos de vencimento do Let's Encrypt |
| Porta interna | `8097` | precisa estar livre |
| Interface de rede | a da rota padrão | ex.: `eth0`, `ens3` |
| Nome exibido na página | hostname | |
| Usuário / senha | `admin` / gerada | a senha é guardada só como hash |

Rodar o mesmo comando de novo **atualiza** o LiveHost e mantém suas configurações.

### Sem perguntas (automação)

```bash
curl -fsSL https://raw.githubusercontent.com/adrianocarllos/livehost/main/install.sh | sudo \
  LIVEHOST_MODE=domain LIVEHOST_DOMAIN=monitor.exemplo.com.br LIVEHOST_EMAIL=voce@exemplo.com.br \
  LIVEHOST_USER=admin LIVEHOST_PASSWORD='uma senha longa' bash
```

As variáveis disponíveis estão na [tabela do README em inglês](README.md#without-questions-automation).

> A opção 1 roda `certbot --agree-tos`: ao escolhê-la você aceita o [contrato do Let's Encrypt](https://letsencrypt.org/repository/).

## Comandos

```bash
sudo livehost status      # estado, endereço, versão
sudo livehost logs        # acompanhar o log
sudo livehost passwd      # trocar usuário/senha
sudo livehost config      # ver configurações (sem o hash da senha)
sudo livehost restart     # depois de editar /etc/livehost/*.conf
sudo livehost update      # versão mais nova, mantendo as configurações
sudo livehost uninstall   # remover (pergunta antes de mexer no nginx)
```

## Trocar ou recuperar a senha

Esqueceu a senha ou quer trocar? No servidor, rode:

```bash
sudo livehost passwd
```

Ele pergunta o usuário (Enter mantém o atual) e a senha nova duas vezes, e reinicia o LiveHost. A senha antiga para de valer na hora, sem reinstalar nada.

Depois de trocar:

- **Feche as abas antigas do LiveHost** ou abra a página numa janela anônima. O navegador continua mandando a senha antiga até as abas serem fechadas.
- **A senha certa está sendo recusada?** Rode `sudo livehost logs` e procure linhas `login failed`. Depois de 10 senhas erradas *diferentes* vindas do mesmo IP, esse IP fica bloqueado por 5 minutos. `sudo livehost restart` libera o bloqueio na hora.

## Como funciona a comunicação

```mermaid
flowchart LR
    B["Seu navegador"] -- "HTTPS :443<br/>login" --> N["nginx<br/>(TLS)"]
    N -- "HTTP 127.0.0.1:8097<br/>(nunca exposto)" --> L["livehost.py<br/>serviço systemd"]
    L -- "lê a cada 1 s<br/>enquanto alguém olha" --> P["/proc<br/>stat · meminfo · net/dev<br/>&lt;pid&gt;/smaps_rollup · cgroup"]
```

1. Você abre a página. O nginx cuida do HTTPS na porta **443** e repassa para o LiveHost em **127.0.0.1:8097**, que só é acessível de dentro do servidor.
2. A página abre uma conexão que fica aberta em **`/stream`** ([Server-Sent Events](https://developer.mozilla.org/pt-BR/docs/Web/API/Server-sent_events)). Enquanto houver alguém conectado, o LiveHost lê o `/proc` uma vez por segundo e envia um JSON pequeno (~3 KB) por essa conexão. Quando o último sai, o coletor dorme.
3. A cada 2 s a página chama **`/ping`** (resposta vazia `204`) e mede o tempo de ida e volta: esse é o relógio de latência — rede + TLS + proxy, a partir de onde *você* está.
4. Nada é gravado em disco. Fechou a aba, os números somem — de propósito.

### Portas

| Porta | Quem escuta | Aberta no firewall? |
|---|---|---|
| `443` (e `80` → redireciona) | nginx | sim (opção 1) |
| `8097` (configurável) | LiveHost, em `127.0.0.1` | **não** — opções 1 e 3 |
| `8097` | LiveHost, em `0.0.0.0` | sim — só na opção 2, HTTP sem criptografia |

### De onde vêm os números

| Relógio / coluna | Fonte |
|---|---|
| CPU | `/proc/stat` (tempo ocupado entre duas leituras) |
| RAM | `/proc/meminfo`: `MemTotal − MemAvailable` (cache que o kernel pode liberar não conta) |
| Disco | `statvfs()` de cada partição real de disco em `/proc/1/mountinfo` (ext4, xfs, btrfs…; sem `/boot`, tmpfs, camadas do Docker ou snaps), somadas, igual ao `df`; o espaço reservado ao root não conta como livre. Passe o mouse no texto abaixo do relógio para ver cada partição |
| Internet | bytes de `/proc/net/dev` na interface escolhida |
| RAM por app | soma do `Pss` de `/proc/<pid>/smaps_rollup` de cada processo do serviço/container |
| CPU por app | `utime + stime` de `/proc/<pid>/stat`, em % da máquina toda |
| Nome do app | unit do systemd (`/proc/<pid>/cgroup`) e o seu `Description=`; nome do container Docker |

## Nomes amigáveis

Edite `/etc/livehost/apps.conf`:

```ini
tomcat.service = Tomcat | Apps web Java
minha-api.service = API de Pedidos | Spring Boot
```

e rode `sudo livehost restart`.

## Segurança

- O LiveHost roda como root **só para ler a memória dos outros processos** (`smaps_rollup`); a unit do systemd remove todas as permissões exceto as necessárias, monta o sistema de arquivos como somente leitura e limita o serviço a 100 MB de RAM / 25 % de CPU.
- Prefira a opção 1 (HTTPS). Na opção 2 a senha trafega **sem criptografia**.
- A página mostra nomes de serviços e consumo — mantenha o login ligado.
- Atrás do seu próprio proxy (opção 3), faça o proxy sobrescrever o `X-Real-IP` e configure `LIVEHOST_TRUST_PROXY=1`.
- Para não confiar automaticamente em código novo, instale uma versão fixa:
  ```bash
  curl -fsSL https://raw.githubusercontent.com/adrianocarllos/livehost/v1.2.0/install.sh | sudo LIVEHOST_VERSION=v1.2.0 bash
  ```

Modelo de segurança completo, limites e como reportar uma falha: [SECURITY.md](SECURITY.md) (em inglês).

## Perguntas frequentes

**Os números são diferentes do `htop`.** O `htop` mostra RES, que conta a memória compartilhada em cada processo (o PostgreSQL parece enorme). O LiveHost usa PSS, cuja soma bate com o total real.

**Dá para ver cada app dentro do Tomcat / de uma JVM?** Não — elas dividem um único processo e uma única memória; o sistema operacional não consegue separar.

## Desinstalar

```bash
sudo livehost uninstall
```

## Licença

[MIT](LICENSE)
