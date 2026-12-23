# anchorscreen: uma tela de alarme de âncora para o Signal K

*[English version](README.md)*

Vigia de fundeio para um Raspberry Pi com **Signal K / OpenPlotter**: uma página para soltar a âncora, ajustar o
raio de giro e acompanhar a trilha do barco, e um **alarme sonoro tocado pelo próprio Pi** num alto-falante pequeno
com amplificador, que funciona sem internet e sem celular.

Feito a bordo do veleiro *Sailing Utopia* (Skysail 39). Projeto irmão do
**[windscreen](https://github.com/modafocabr/windscreen)**, a tela de vento. Os dois são independentes: cada um
instala e roda sozinho.

> **Situação: 0.6.0, em desenvolvimento.** Instalado e funcionando no nosso Pi (comandos, kiosk na DSI). A tela
> meio a meio com o windscreen foi testada com os simuladores e ainda vai ser conferida no barco. Ver o
> [changelog](CHANGELOG.md).

![Fundeado](docs/img/screen-day.png)

| Alarme, noite, meia tela | Alarme no celular |
|---|---|
| ![Alarme](docs/img/alarm-half-night.png) | <img src="docs/img/phone.png" width="260" alt="Celular"> |

## Recursos

- **A vigilância é feita pelo [signalk-anchoralarm-plugin](https://github.com/sbender9/signalk-anchoralarm-plugin)**
  (Scott Bender). O anchorscreen não refaz o cálculo: acompanha os valores `navigation.anchor.*` e a notificação
  `notifications.navigation.anchor` do plugin, e manda os comandos pela API REST dele.
- **Soltar, definir o raio, informar o cabo, levantar** pela página. "Raio = dist. + 10 m" põe o raio na distância
  atual mais uma margem (`AS_RADIUS_MARGIN_M`); "Definir raio" escolhe um número com botões +/− (a DSI não tem
  teclado). Levantar pede confirmação.
- **Som a bordo**, tocado pelo Pi com `aplay` (ALSA). Três padrões, gerados pelo próprio anchorscreen (sem arquivo
  de áudio de terceiros): sirene de dois tons (fora do raio), dois bipes curtos (raio de aviso) e um tom descendo
  (alguma coisa na cadeia falhou). **"Testar som"** toca a sirene por 5 s. Na partida o anchorscreen toca 0,2 s de
  silêncio no dispositivo de áudio (nada audível), para um dispositivo ocupado ou ausente aparecer como "Sem som no
  Pi" na hora, e não só quando o alarme precisar tocar; enquanto falhar, tenta de novo a cada minuto. Abrir a saída
  de 3,5 mm do Pi pode dar um estalinho em alguns alto-falantes: conferir quando houver um ligado.
- **Silenciar** para o som até o alarme acabar (o barco voltar para dentro do raio). Volta a tocar se piorar (aviso
  → fora do raio) ou se o barco se afastar mais `AS_SILENCE_REARM_M` (15 m) de onde estava ao silenciar, para um
  barco que continua garrando não ficar quieto a noite toda. Uma falha silenciada (sem Signal K, sem GPS, plugin
  parado) volta a tocar depois de `AS_SILENCE_FAULT_S` (15 min): sem dado não dá para saber se o barco está garrando.
- **Vigias próprias, para nunca ficar quieto achando que está tudo bem.** Com a âncora no fundo, também dispara
  quando o Signal K não responde ou recusa o token, quando o GPS para de mandar posição e quando o plugin não existe
  ou para de publicar; nesse último caso o anchorscreen confere o raio sozinho. As carências contam a partir do
  último dado bom, não da última reconexão, então um Signal K reiniciando em loop não consegue calar o alarme.
  A única exceção é logo depois do boot do Pi: o Signal K leva uns 45 s para responder, então até a primeira
  conexão "sem Signal K" e "sem GPS" esperam o sistema completar `AS_BOOT_GRACE_S` (90 s, lido do `/proc/uptime`)
  ligado, e o prazo do GPS conta a partir dessa primeira conexão. Um reinício do serviço mais tarde (atualização,
  queda) não ganha carência, e depois da primeira conexão valem os prazos normais.
- **Lembra que está fundeado** entre reinícios (`anchorscreen-state.json`). Só um "levantou" explícito do Signal K
  (ou da página) encerra a vigia; um Signal K que volta sem os dados do plugin é falha, não levantamento.
- **O celular também pode tocar**: o botão **SOM** na barra de cima faz aquele celular ou tablet tocar o alarme (e
  vibrar, no Android) enquanto a página está aberta e a tela ligada. Também toca se perder contato com o Pi com a
  âncora no fundo. Não é notificação push: celular bloqueado fica quieto (push está nos planos).
- **Mapa sem internet**: âncora, raio de alarme, raio de aviso, barco, linha até a âncora e a trilha das últimas
  24 h, desenhados em SVG, norte para cima, com anéis de distância.
- **Aviso de "sem conexão"** quando a página perde o `anchorscreen.py`, e etiquetas na barra de cima quando o
  Signal K cai, pede login, o plugin não existe ou o Pi está sem som funcionando.
- **Modo noite vermelho** pela altura do sol, igual ao windscreen. Uma página só, responsiva: DSI (800×480), meia
  DSI (400×480), TV, tablets e celulares.
- **Sem dependências**: só a biblioteca padrão do Python 3.7+ e um arquivo HTML.

Idioma da interface: **português (pt-BR)**.

## Como funciona

```
GPS ──▶ Signal K ◀──▶ signalk-anchoralarm-plugin (vigia, notificações)
           │  websocket: navigation.position, navigation.anchor.*, notifications.navigation.anchor
           │  REST: /plugins/anchoralarm/dropAnchor | setRadius | setRodeLength | raiseAnchor
           ▼
     anchorscreen.py ── vigias ── aplay ──▶ alto-falante no P2 (3,5 mm)
           │
           └── HTTP + Server-Sent Events (página na :8100) ──▶ DSI, TV, celulares
```

O que o plugin faz, pelo código dele ([`src/index.ts`](https://github.com/sbender9/signalk-anchoralarm-plugin/blob/master/src/index.ts), versão 2.0.1):

- `dropAnchor` marca a âncora na posição da proa. Sem raio ainda não há com o que comparar: a página mostra
  **INCOMPLETO** até você definir. Se não definir, o plugin avisa "The anchoring process has not been completed"
  depois do "Incomplete Anchor Alarm Time" (10 min por padrão).
- `setRadius` sem valor usa a distância atual mais o "Fudge Factor" do plugin. O anchorscreen manda um raio
  explícito (distância + `AS_RADIUS_MARGIN_M`), a não ser que ela seja 0.
- Fora do raio a notificação vai para o "State" configurado no plugin (`emergency` por padrão); passando da
  "Warning Percentage" vai para `warn` (só se "Send a notification when past the warning percentage" estiver ligado).
- Como o anchorscreen lê isso:
  - **Fora do raio sempre toca como alarme**, mesmo se o State do plugin estiver em `warn` ou se outro app tirou
    `"sound"` do `method` da notificação. O plugin mantém o `method` anterior enquanto a notificação não volta a
    `normal`, então silenciar um aviso em outro lugar calaria o alarme de garrar que vem depois.
  - O **aviso** segue o `method` (sem `"sound"`, sem som).
  - **"No position received"**: o plugin 2.0.1 manda com o State configurado e nunca limpa quando o GPS volta (ele
    compara `alarmSent === null`, que nunca é verdade). O anchorscreen ignora enquanto as posições chegam e usa a
    vigia de GPS própria.
  - Notificação do plugin que sobrou depois de levantar a âncora não toca.
  - **O anchorscreen também confere o raio sozinho**, diga o que disser a notificação: se a distância passa do raio
    por `AS_OUT_CONFIRM_S` (30 s) e o plugin não está alarmando, ele toca. Isso cobre o "No position received" preso
    (quando o GPS volta com o barco já fora, o estado do plugin não muda e ele não manda nada novo) e respeita um
    "delay" curto do plugin. Se já estava tocando por estar fora, continua tocando sem esperar.

## Requisitos (lado do Signal K)

1. **signalk-anchoralarm-plugin** instalado e ligado (admin do Signal K → Appstore). Revise as configurações do
   plugin: State, Warning Percentage e a notificação dela, Fudge Factor, No position alarm, Incomplete Anchor Alarm
   Time, e "The height of the bow from the water" (altura do rolete de proa, usada no comprimento da amarra).
   - **Posição da antena do GPS:** admin do Signal K, **Server → Settings → Vessel Base Data → GPS Distance From
     Bow**, em metros da antena até o rolete de proa (vira `sensors.gps.fromBow`). Ao soltar a âncora, o plugin
     leva a posição do barco para a frente por essa distância, na direção de `navigation.headingTrue`, e a marca
     da âncora fica na proa; e soma a mesma distância ao raio calculado pela amarra. Sem proa verdadeira no
     Signal K, o deslocamento não é aplicado ao soltar
     ([`computeBowLocation`](https://github.com/sbender9/signalk-anchoralarm-plugin/blob/master/src/index.ts);
     o campo está em [`VesselConfiguration.js`](https://github.com/SignalK/signalk-server/blob/v2.6.2/packages/server-admin-ui/src/views/ServerConfig/VesselConfiguration.js)).
2. **Um usuário do Signal K com permissão Admin** para o anchorscreen. O Signal K só deixa um admin usar as rotas
   REST de um plugin (`/plugins/anchoralarm/...`), a não ser que o plugin declare uma permissão menor para elas, e
   o signalk-anchoralarm-plugin 2.0.1 não declara ([`tokensecurity.ts`](https://github.com/SignalK/signalk-server/blob/master/src/tokensecurity.ts),
   `pluginAuthenticationMiddleware`; com Read/Write a página mostra "o token precisa de permissão de escrita"). Com
   a segurança ligada:
   1. Admin do Signal K, **Security → Users → Add**: User ID `anchorscreen`, qualquer senha, Permissions
      **Admin**.
   2. No Pi:
      ```bash
      (umask 077; "$(npm root -g)/signalk-server/bin/signalk-generate-token" -u anchorscreen -e 10y -s ~/.signalk/security.json > ~/anchorscreen/sk-token)
      chmod 600 ~/anchorscreen/sk-token
      ```
   O token fica só no Pi, legível só pelo seu usuário. Se um comando falhar, a página mostra a resposta do
   servidor.

## Instalando no Pi

Raspberry Pi OS / OpenPlotter com desktop **X11** (não Wayland), Python 3.7+, Chromium, `aplay` (alsa-utils).

```bash
git clone https://github.com/modafocabr/anchorscreen.git ~/anchorscreen-src
cd ~/anchorscreen-src && bash install.sh
```

O instalador copia o app para `~/anchorscreen`, cria o `anchorscreen.env` a partir do exemplo (só na primeira
vez), instala e liga o serviço systemd `anchorscreen` (com o seu usuário, `DISPLAY=:0`) e avisa o que faltar
(Chromium, `xset`, `xrandr`, `aplay`, grupo `audio`, porta ocupada, Wayland). Depois, crie o token do Signal K (ver
Requisitos) e aperte **Testar som** na página.

Atualizar: `cd ~/anchorscreen-src && git pull && bash install.sh` (configuração, token e estado ficam).
Remover: `bash ~/anchorscreen/uninstall.sh` (configuração, token e estado ficam).

## A telinha DSI

Com a âncora no fundo, o anchorscreen abre sozinho em tela cheia na telinha DSI do Pi (Chromium em modo kiosk,
monitor achado pelo `xrandr --current --listmonitors`) e deixa ela acesa a noite toda: acorda o X a cada 10 s e desliga o
protetor de tela/DPMS do X (`AS_NO_DPMS`; fica desligado até o X reiniciar, como no windscreen). As cores seguem o sol
(vermelho de noite). No nosso barco o touch da DSI não funciona: a página é usada com o mouse, e silenciar também
funciona pelo celular.

![Vento e âncora lado a lado](docs/img/split-night.png)

| Âncora no fundo | Instrumentos ligados (`/dev/shm/wind_active`) | Alarme tocando | Na DSI |
|---|---|---|---|
| não | – | – | nada do anchorscreen (windscreen como sempre) |
| sim | não | não | âncora, tela cheia |
| sim | sim | não | **vento e âncora lado a lado**, compactos |
| sim | tanto faz | sim | **âncora, tela cheia**, até o alarme acabar ou ser silenciado |

É sempre uma janela só, em tela cheia (`/kiosk`): uma página-moldura que mostra a página da âncora sozinha ou ao
lado da página do windscreen no layout compacto (`AS_WIND_URL`, padrão `http://localhost:8099/?layout=half`; âncora
à direita, `AS_SPLIT_SIDE`). Trocar de layout não fecha nem reabre nada. **O lado a lado precisa do windscreen 1.2.0
ou mais novo**, que deixa a DSI com o anchorscreen enquanto existir `/dev/shm/anchor_active`; um windscreen antigo
abre a janela dele por cima.

"Alarme tocando" é qualquer coisa que o Pi esteja tocando: fora do raio, raio de aviso e falhas. Silenciar volta para
o lado a lado na hora; um alarme que acaba sozinho segura a tela cheia mais `AS_ALARM_HOLD_S` (15 s), para um barco
bem no limite do raio não fazer a tela piscar.

No alarme ele também acende o backlight da DSI (`/sys/class/backlight`, `AS_BACKLIGHT`). Quando a TV liga ou
desliga, a DSI muda de lugar no desktop; o anchorscreen percebe (pelo layout e por onde a página diz que a janela
está) e reabre a janela na DSI. Ele só lê o layout das telas: nunca troca modo de vídeo.

Se você usa o [`screen-idle.sh`](https://github.com/modafocabr/windscreen/blob/main/tools/screen-idle.sh) do
windscreen (apaga o backlight depois de 1 min sem mexer), o instalador acrescenta uma linha para ele não apagar
enquanto existir `/dev/shm/anchor_active`, e outra para o backlight ficar em pelo menos `AS_SCREEN_MIN_PCT` (25 %)
enquanto a tela do vento ou da âncora estiver na DSI (`/dev/shm/wind_active` ou `/dev/shm/anchor_screen`): de noite o
brilho pelo sol desce a 8 %, difícil de ler fundeado. Sem essas telas o brilho fica por conta do script; quando o sol
dá mais, vale o maior (essas linhas só olham se o sinal existe, então um sinal deixado por um app que foi morto mantém o
mínimo até ser apagado ou o Pi reiniciar). Backup em `screen-idle.sh.bak-anchorscreen`; o desinstalador tira as duas linhas. Para mudar
o mínimo, ponha `AS_SCREEN_MIN_PCT` no `anchorscreen.env` e rode o `install.sh` de novo (`0` tira a linha).

Os dois apps só dividem arquivos-sinal em `/dev/shm`: `anchor_screen` (a janela do anchorscreen está na DSI,
renovado a cada 10 s) e `wind_active` (instrumentos ligados, renovado a cada segundo). Sinal com mais de 60 s é
ignorado, então um app que morreu sem limpar nunca esconde o outro; com `AS_KIOSK=0`, ou se o Chromium não abrir,
não existe `anchor_screen` e o windscreen continua mostrando o vento como antes.

## Testando sem barco

```bash
python3 tools/sim_signalk.py 3000 &     # Signal K + plugin de alarme de âncora falsos
AS_STATE=/tmp/as-state.json AS_SOUND_DIR=/tmp/as-sounds AS_FLAG_ACTIVE=/tmp/anchor_active \
  AS_FLAG_ALARM=/tmp/anchor_alarm python3 anchorscreen.py
# abrir http://localhost:8100/
```

O simulador segue a lógica do plugin (simplificada, inclusive o "No position received" que não limpa) e tem
controles de teste: `curl -X POST localhost:3000/sim/drag` (a âncora garra), `/sim/hold`, `/sim/gps-off`,
`/sim/gps-on`, `/sim/plugin-off`, `/sim/plugin-on`, `/sim/silence`. `SIM_TOKEN=x` faz ele exigir token.

Testes de unidade: `python3 -m unittest discover -s tests`. `?static=1` carrega o estado uma vez, sem o fluxo ao
vivo (para prints de tela).

## Configuração

Tudo opcional, ver [anchorscreen.env.example](anchorscreen.env.example):

| Variável | Padrão | |
|---|---|---|
| `SK_HOST` / `SK_PORT` | `127.0.0.1` / `3000` | servidor Signal K |
| `AS_SK_TOKEN_FILE` | `~/anchorscreen/sk-token` | arquivo com o token do Signal K (usuário admin, ver Requisitos) |
| `AS_SK_TOKEN` | *(vazio)* | o próprio token; vale mais que o arquivo |
| `AS_HTTP_BIND` / `AS_HTTP_PORT` | `0.0.0.0` / `8100` | página e API |
| `AS_ALLOWED_NETS` | loopback, redes privadas, Tailscale | redes de cliente aceitas (ver Segurança) |
| `AS_ALLOWED_HOSTS` | `openplotter,openplotter.local` | nomes aceitos além de IPs e `localhost` |
| `AS_AUDIO_PLAYER` | `aplay` | |
| `AS_AUDIO_DEVICE` | *(padrão do ALSA)* | ex.: a saída P2; listar com `aplay -l` |
| `AS_SOUND_DIR` | `~/anchorscreen/sounds` | onde ficam os WAV gerados |
| `AS_RADIUS_MARGIN_M` | `10` | margem somada por "Raio = dist. + …"; `0` = deixa o plugin usar o Fudge Factor |
| `AS_SILENCE_REARM_M` | `15` | alarme silenciado volta a tocar se o barco se afastar mais isso; `0` = desligado |
| `AS_SILENCE_FAULT_S` | `900` | falha silenciada (Signal K, GPS, plugin) volta a tocar depois desses segundos; `0` = desligado |
| `AS_OUT_CONFIRM_S` | `30` | segundos acima do raio, com o plugin quieto, antes da conferência própria alarmar |
| `AS_SK_LOST_S` | `30` | segundos sem Signal K antes de alarmar (só com âncora no fundo) |
| `AS_POS_STALE_S` | `30` | segundos sem posição do GPS antes de alarmar |
| `AS_BOOT_GRACE_S` | `90` | logo depois do boot do Pi, até a primeira conexão com o Signal K: "sem Signal K" e "sem GPS" esperam o sistema ter este tempo (s) ligado |
| `AS_PLUGIN_STALE_S` | `90` | segundos sem o plugin publicar antes de alarmar |
| `AS_STATE` | `~/anchorscreen/anchorscreen-state.json` | âncora, raio e trilha lembrados |
| `AS_FLAG_ACTIVE` / `AS_FLAG_ALARM` | `/dev/shm/anchor_active` / `/dev/shm/anchor_alarm` | âncora no fundo / alarme tocando, para o script da luz de fundo e scripts seus |
| `AS_FLAG_SCREEN` | `/dev/shm/anchor_screen` | existe enquanto a janela do anchorscreen está na DSI; aí o windscreen 1.2+ não abre a dele |
| `AS_KIOSK` | `1` | abre a página sozinho na DSI; `0` = não abre (o X continua sendo acordado no alarme) |
| `AS_MONITOR` | `DSI` | nome do monitor (ou parte dele) no `xrandr --listmonitors` |
| `AS_GEOMETRY` | *(vazio)* | `x,y,w,h` fixo em vez de procurar o monitor |
| `AS_WIND_FLAG` | `/dev/shm/wind_active` | arquivo do windscreen: enquanto estiver renovado, a DSI mostra vento e âncora lado a lado; vazio = ignora |
| `AS_WIND_URL` | `http://localhost:8099/?layout=half` | página compacta do windscreen mostrada na metade esquerda |
| `AS_SPLIT_SIDE` | `right` | lado da âncora no meio a meio (`right` ou `left`) |
| `AS_NO_DPMS` | `1` | desliga protetor de tela/DPMS do X com a âncora no fundo (quem apaga é o backlight) |
| `AS_BACKLIGHT` | *(o primeiro de `/sys/class/backlight`)* | backlight aceso no alarme; `off` = não mexe |
| `AS_ALARM_HOLD_S` | `15` | segundos que o alarme fica em tela cheia depois de acabar sozinho (instrumentos ligados) |
| `AS_SCREEN_MIN_PCT` | `25` | brilho mínimo da DSI (%) com vento ou âncora na tela, pelo `screen-idle.sh`; lido pelo `install.sh`; `0` = nenhum |
| `AS_DISPLAY` / `AS_XAUTHORITY` / `AS_PROFILE` | `:0` / `~/.Xauthority` / `~/.anchorscreen-chromium` | display do X e o perfil próprio do Chromium do kiosk |

## Seu próprio domínio com HTTPS (opcional)

Em vez de `http://100.x.y.z:8100/`, a página pode responder em `https://ancora.exemplo.com.br/` (e o windscreen em
`https://vento.exemplo.com.br/`), com certificado de verdade, e continuar acessível só pelo Tailscale. Os registros
de DNS apontam para o endereço do Pi no Tailscale, e o certificado vem do Let's Encrypt pelo desafio DNS-01, que
não precisa de porta aberta ([Let's Encrypt, tipos de desafio](https://letsencrypt.org/docs/challenge-types/)). O
[Caddy](https://caddyserver.com/) no Pi faz o HTTPS e repassa para os dois apps.

O anchorscreen atrás do proxy: toda conexão passa a vir de 127.0.0.1, então o anchorscreen pega o endereço do
cliente no `X-Forwarded-For`, só de conexão do loopback (um processo do Pi) e só o último endereço da lista (o que o
Caddy viu; o Caddy ignora o `X-Forwarded-*` mandado pelo cliente,
[reverse_proxy](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy)). O `AS_ALLOWED_NETS` vale para
esse endereço, e requisição com cabeçalho de proxy nunca conta como o kiosk. O teto de conexões do anchorscreen
não enxerga os clientes atrás do proxy (o de páginas abertas enxerga), então o Caddy limita as conexões dele com o
anchorscreen (`max_conns_per_host`, os mesmos 64 do teto do anchorscreen).

Passos (domínio de exemplo `exemplo.com.br`, endereço do Tailscale `100.x.y.z`; faça backup do Pi antes):

1. **DNS** (aqui na Cloudflare, plano grátis): registros `A` `ancora` e `vento` → `100.x.y.z`, proxy
   **desligado** (nuvem cinza, "DNS only"). Um token de API para o DNS-01: My Profile → API Tokens → Create Token,
   permissões **Zone · Zone · Read** e **Zone · DNS · Edit**, só para a sua zona
   ([caddy-dns/cloudflare](https://github.com/caddy-dns/cloudflare)). O token fica só no Pi.
2. **Portas 80/443.** O Pi-hole v6 serve a página de admin nas 80/443 por padrão (`webserver.port`
   `80o,443os,[::]:80o,[::]:443os`). Mude; o DNS (53) não é afetado ([Pi-hole, configuração do FTL](https://docs.pi-hole.net/ftldns/configfile/)):
   ```bash
   sudo cp /etc/pihole/pihole.toml ~/pihole.toml.bak
   sudo pihole-FTL --config webserver.port "8081o,8443os,[::]:8081o,[::]:8443os"
   sudo ss -ltnp | grep -E ':(80|443|8081|8443) '
   ```
   O FTL deve reiniciar sozinho (o DNS para por um instante); se o `ss` ainda mostrar ele nas 80/443,
   `sudo systemctl restart pihole-FTL`. O admin passa a ficar em `http://<pi>:8081/admin`.
3. **Caddy** pelo repositório apt dele ([instalação](https://caddyserver.com/docs/install), inclui arm64), mais o
   módulo de DNS da Cloudflare ([`caddy add-package`](https://caddyserver.com/docs/command-line), marcado como
   experimental):
   ```bash
   sudo apt install -y debian-keyring debian-archive-keyring apt-transport-https curl
   curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | sudo gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
   curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | sudo tee /etc/apt/sources.list.d/caddy-stable.list
   sudo chmod o+r /usr/share/keyrings/caddy-stable-archive-keyring.gpg /etc/apt/sources.list.d/caddy-stable.list
   sudo apt update && sudo apt install -y caddy
   sudo caddy add-package github.com/caddy-dns/cloudflare
   sudo apt-mark hold caddy   # um apt upgrade poria de volta o binário sem o módulo
   caddy list-modules | grep cloudflare
   ```
   Com o pacote travado, atualize o Caddy com `sudo caddy upgrade && sudo systemctl restart caddy`, que mantém o
   módulo ([`caddy upgrade`](https://caddyserver.com/docs/command-line#caddy-upgrade), também experimental).
4. **O token para o Caddy** ([variáveis de ambiente](https://caddyserver.com/docs/running#environment-variables)):
   ```bash
   sudo install -m 600 /dev/null /etc/caddy/.env
   sudo nano /etc/caddy/.env          # uma linha: CF_API_TOKEN=<token>, sem aspas
   sudo systemctl edit caddy          # acrescente as duas linhas abaixo e salve
   ```
   ```ini
   [Service]
   EnvironmentFile=/etc/caddy/.env
   ```
5. **`/etc/caddy/Caddyfile`** (na primeira vez, troque o arquivo inteiro; se já tiver um, acrescente os dois blocos
   de site e mantenha o resto, senão os outros sites somem):
   ```
   (cf) {
   	tls {
   		dns cloudflare {env.CF_API_TOKEN}
   		resolvers 1.1.1.1
   	}
   }
   ancora.exemplo.com.br {
   	import cf
   	reverse_proxy 127.0.0.1:8100 {
   		transport http {
   			max_conns_per_host 64
   		}
   	}
   }
   vento.exemplo.com.br {
   	import cf
   	reverse_proxy 127.0.0.1:8099
   }
   ```
   ```bash
   sudo sh -c 'set -a; . /etc/caddy/.env; caddy validate --config /etc/caddy/Caddyfile'
   sudo systemctl restart caddy && journalctl -u caddy -n 30 --no-pager
   ```
   O log mostra "certificate obtained successfully" para cada nome. Os Server-Sent Events passam sem buffer (o
   Caddy descarrega `text/event-stream` na hora). O `caddy validate` rodado na mão não lê o `/etc/caddy/.env` (só
   o serviço lê), por isso o `set -a`: sem ele a checagem falha com `API token '' appears invalid`.
6. **O anchorscreen aceita o nome**: no `~/anchorscreen/anchorscreen.env`
   `AS_ALLOWED_HOSTS=openplotter,openplotter.local,ancora.exemplo.com.br`, depois
   `sudo systemctl restart anchorscreen` (o estado da âncora é mantido). Sem isso a página responde 421.

Com o Tailscale ligado, abra `https://ancora.exemplo.com.br/` no celular. Os endereços antigos continuam valendo.
O windscreen 1.3.0+ tem as mesmas checagens: ponha o domínio dele no `WS_ALLOWED_HOSTS` do
`~/windscreen/windscreen.env` e reinicie.

Os registros de DNS só levam aparelhos do Tailscale ao Pi, mas o Caddy e as portas dos apps também respondem na rede
do barco. Para aceitar só o próprio Pi e o Tailscale, use `AS_ALLOWED_NETS=127.0.0.0/8,::1/128,100.64.0.0/10,fd7a:115c:a1e0::/48` (e o
mesmo no `WS_ALLOWED_NETS`). Mantenha o loopback: o kiosk da DSI e os apps lendo uns aos outros vêm dele.

## API

| Endpoint | |
|---|---|
| `GET /api/state` | âncora, raio, distância, rumo, idade da posição, causas de alarme, estado do som |
| `GET /api/track` | trilha desde que a âncora foi solta, `[lat, lon, hora unix]` a cada 30 s, até 24 h |
| `GET /api/stream` | Server-Sent Events: `state` a cada mudança, pelo menos uma vez por segundo |
| `POST /api/drop` | `{}` ou `{"radius": m}` |
| `POST /api/radius` | `{}` (distância atual + margem) ou `{"radius": m}` (5 a 1000) |
| `POST /api/rode` | `{"length": m}` |
| `POST /api/raise` | `{"confirm": true}` |
| `POST /api/silence` | silencia o que está tocando (ver Recursos) |
| `POST /api/sound-test` | toca a sirene por 5 s no Pi |
| `GET /kiosk` | a página-moldura da DSI (só do próprio Pi) |
| `POST /api/where` | a janela do kiosk informa onde está (só do próprio Pi) |

Os `POST` precisam do cabeçalho `X-Anchorscreen: 1` (ver Segurança). `?theme=day|night` força o tema.

## Segurança

A página **não tem login**, igual ao windscreen: a rede do barco é só nossa e o acesso remoto é só pelo Tailscale.
Não exponha a porta 8100 na internet e, se o Pi entrar num Wi-Fi de marina (também rede privada), restrinja
`AS_ALLOWED_NETS` às suas redes, por exemplo `127.0.0.0/8,192.168.1.0/24,100.64.0.0/10`. A faixa 100.64.0.0/10 do
Tailscale é também a de NAT de operadora ([RFC 6598](https://www.rfc-editor.org/info/rfc6598/)), que alguns hotspots e
provedores usam na rede local; se for o seu caso, liste os seus endereços do Tailscale.

Dentro disso, o anchorscreen protege os comandos contra outros sites abertos num celular da mesma rede:

- só clientes de `AS_ALLOWED_NETS` (por padrão o próprio Pi, redes privadas e o 100.64.0.0/10 do Tailscale);
- os comandos exigem um cabeçalho próprio, o que faz o navegador, vindo de outro site, mandar um preflight de CORS
  que o anchorscreen recusa, e `Origin` de outro site é recusado;
- só endereços IP, `localhost` e os nomes de `AS_ALLOWED_HOSTS` são aceitos como `Host` (DNS rebinding);
- a página só pode ser embutida por ela mesma (a moldura da DSI; `X-Frame-Options: SAMEORIGIN`, CSP
  `frame-ancestors 'self'`), e a moldura `/kiosk` só abre no próprio Pi;
- texto vindo do Signal K nunca entra como HTML;
- tempo limite nos sockets e teto de conexões, páginas abertas e tamanho do corpo (o próprio Pi nunca fica de fora).

O Signal K escuta na porta 3000 e o plugin também aceita comandos lá (REST e PUT): mantenha a segurança do próprio
Signal K ligada. O arquivo do token deve ser legível só pelo seu usuário (`chmod 600`).

## Referências

- Plugin de alarme de âncora, API REST, notificações e configurações:
  [signalk-anchoralarm-plugin `src/index.ts`](https://github.com/sbender9/signalk-anchoralarm-plugin/blob/master/src/index.ts) (versão 2.0.1).
- Caminhos e notificações do Signal K: [especificação do Signal K](https://signalk.org/specification/latest/).
- Geração de token: `signalk-generate-token`, que vem com o [signalk-server](https://github.com/SignalK/signalk-server).
- Altura do sol para o modo noite automático: [NOAA GML, General Solar Position Calculations](https://gml.noaa.gov/grad/solcalc/solareqns.PDF).
- Proteções contra outros sites: [OWASP CSRF Prevention Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html) (cabeçalhos próprios) e [MDN, Preflight request](https://developer.mozilla.org/en-US/docs/Glossary/Preflight_request).
- Faixa de endereços do Tailscale 100.64.0.0/10: [Tailscale, IP address assignment](https://tailscale.com/kb/1033/ip-and-dns-addresses).
- Áudio no navegador depois de um toque: [MDN, Autoplay guide](https://developer.mozilla.org/en-US/docs/Web/Media/Autoplay_guide); vibração: [MDN, Vibration API](https://developer.mozilla.org/en-US/docs/Web/API/Vibration_API).

## Licença

[MIT](LICENSE), © Matheus Rocha, S/V *Sailing Utopia*.
