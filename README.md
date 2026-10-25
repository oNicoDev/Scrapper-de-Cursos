# Backup offline de curso

Script que abre uma aula já carregada no seu Chrome, extrai título/descrição,
baixa o vídeo e os anexos, e avança automaticamente pra próxima aula — criando
uma cópia local organizada por curso/módulo/aula.

Suporta **Hubla** (app.hub.la), **Hotmart Club** (hotmart.com/…/club/…) e a
**área de membros atual da Kiwify** (members.kiwify.com). A Hubla é o padrão;
para as outras plataformas, defina a variável de ambiente antes de rodar:

```
$env:SCRAPER_PLATFORM = "hotmart"
python main.py
```

Para Kiwify:

```
$env:SCRAPER_PLATFORM = "kiwify"
python main.py
```

Abra uma aula do curso na janela de Chrome com depuração remota antes de rodar.
O perfil Kiwify lê a lista ordenada de aulas na barra lateral, inclusive em
módulos fechados, e visita cada aula na sequência. Aulas só com texto ou anexo
seguem no fluxo sem serem marcadas como falha de vídeo. Foi validado na versão
atual de `members.kiwify.com`; áreas antigas e domínios personalizados ainda
precisam de verificação com uma aula real.

---

## 1. Pré-requisitos

- **Python 3.10+** — [python.org/downloads](https://www.python.org/downloads/). No instalador, marque "Add python.exe to PATH".
- **Google Chrome** instalado (o script controla uma janela dele via debug remoto).
- **ffmpeg** no PATH do Windows — necessário pro yt-dlp remuxar o vídeo (HLS → mp4).
  - Baixe em [gyan.dev/ffmpeg/builds](https://www.gyan.dev/ffmpeg/builds/) (build "full" ou "essentials"), extraia, e adicione a pasta `bin` ao PATH do Windows (Painel de Controle → Sistema → Configurações avançadas → Variáveis de Ambiente).
  - Teste no terminal: `ffmpeg -version` deve mostrar a versão, não erro de "comando não encontrado".

## 2. Instalação (uma vez só)

Abra o PowerShell ou Prompt de Comando **dentro da pasta do projeto** e rode:

```
pip install -r requirements.txt
python -m playwright install chromium
```

## 3. Como rodar

### Passo 1 — abrir o Chrome em modo debug

Feche todas as janelas do Chrome primeiro. Depois abra assim (PowerShell/cmd):

```
"C:\Program Files\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9222 --user-data-dir="C:\chrome-debug-profile"
```

Isso abre uma janela do Chrome separada do seu perfil normal (não mexe nos
seus dados/senhas salvos). Na primeira vez você vai precisar logar no curso
de novo nessa janela — depois disso a sessão fica salva em `C:\chrome-debug-profile`
e você não precisa logar de novo nas próximas execuções.

### Passo 2 — abrir a aula

Navegue até a **primeira aula do módulo** que você quer baixar e deixe essa
aba ativa.

### Passo 3 — rodar o script

Em outro terminal, dentro da pasta do projeto:

```
python main.py
```

Para fazer um teste curto antes de baixar todo o curso, use
`python main.py --max-lessons 1`. O mesmo limite funciona com `--resume`.

O script vai processar a aula aberta e avançar automaticamente até o fim do
curso. Na Kiwify, ele segue a ordem das aulas na barra lateral; nas outras
plataformas, usa o controle de próxima aula da página.

Pra interromper no meio, feche o terminal ou `Ctrl+C`. Nenhum trabalho já
salvo em disco é perdido.

## 4. O que ele salva

```
downloads/
  {Nome do Curso}/
    {NN} - {Nome do Módulo}/
      {NN} - {Título da Aula}/
        {Título da Aula}.md     (descrição da aula, se existir)
        {Título da Aula}.mp4
        {anexos com o nome original, ex: Ebook.pdf}
```

### Materiais da aula (Hotmart)

A aba "Materiais" da Hotmart mistura duas coisas, e cada uma tem um destino:

- **Arquivo** (xlsx, pdf…) é baixado pra pasta da aula com o nome original.
- **Leitura complementar** (Google Docs, MindMeister…) não é arquivo: o link vai
  pra uma seção `## Materiais complementares` no fim do `.md` da aula.

Por isso uma aula pode ter `.md` sem ter descrição — as aulas que são só
material geram o `.md` apenas com essa seção. Aulas assim também não têm vídeo, e
o scraper detecta isso pela API (`hasMedia`) em vez de gastar o timeout de sniff
pra concluir que não há o que baixar.

A lista de materiais vem da API (`/v1/pages/{hash}/complementary-content`), não da
tela. Isso é deliberado: ler do DOM logo depois de trocar de aula pegava a página
antes das abas renderizarem, e "aba ainda não existe" era indistinguível de "esta
aula não tem materiais" — o scraper perdia material em silêncio. A API responde a
mesma coisa independentemente do estado do render.

## 5. Logs e retomada

- Cada execução grava um log completo (igual ao que aparece no terminal) em
  `logs/run_{data}_{hora}.log`.
- Cada curso tem um arquivo `downloads/{Curso}/_progress.jsonl` — uma linha
  JSON por aula processada, com status de vídeo/descrição/anexos e a URL da
  aula. É esse arquivo que registra o que já foi feito.
- **Se um vídeo ou anexo falhar** (rede caiu, plataforma travou etc.), o
  script não quebra: ele registra o erro, segue pra próxima aula, e no final
  imprime um **resumo com a lista de tudo que falhou** — tanto no terminal
  quanto no arquivo de log.
- **Se um arquivo já existe em disco** (rodou antes e já baixou), o script
  detecta e pula — não baixa de novo. Então rodar o script de novo do zero
  numa pasta já parcialmente baixada é seguro e rápido (só baixa o que falta).
- **Pra retomar de propósito de onde parou** (ex: o script travou ou você
  interrompeu no meio), abra o Chrome debug de novo (passo 1), deixe **qualquer
  aba do mesmo curso** aberta, e rode:
  ```
  python main.py --resume
  ```
  Ele lê o `_progress.jsonl` do curso, navega até a última aula registrada
  como concluída, avança uma vez, e continua o processamento dali — sem
  precisar você achar manualmente onde parou.

## 6. Limitações conhecidas

- **DRM (Widevine)**: se a plataforma usa streaming criptografado, o vídeo não
  é baixável por nenhuma ferramenta — os segmentos exigem chave de licença,
  isso é limite técnico, não do script. Na Hotmart o DRM é **opcional e
  decidido pelo produtor**: o script lê a flag `playDrm` do JWT do player e
  marca a aula como `drm` no progresso, sem gastar o timeout de sniff. Numa
  plataforma sem esse sinal, cheque à mão em DevTools → Network: se o manifest
  tiver `#EXT-X-KEY` com `KEYFORMAT="com.widevine.alpha"`, é DRM. Atenção que
  `METHOD=AES-128` com `URI=` **não** é DRM — o yt-dlp decripta sozinho.
- `COOKIES_FROM_BROWSER` (em `config.py`) está desligado por padrão — Chrome
  151+ com App-Bound Encryption quebra a leitura de cookies do yt-dlp no
  Windows (erro DPAPI). Só religue se a plataforma exigir cookie de sessão
  pra autorizar o download (Hubla não exige).

### Pendências em aberto

- **Nem toda aula tem player, e isso afeta mais do que o download do vídeo.** As
  aulas de só material (ex: "Arquivo para Baixar", no módulo 09) não têm
  `#hotmart-player-embed` nenhum. Qualquer espera por esse iframe como se fosse
  obrigatório estoura timeout nelas. Foi o que truncou um run em 100 de 187 aulas:
  `go_to_next_lesson` esperava o player pra confirmar que a navegação concluiu, o
  timeout caía no `except PWTimeout`, e o código tratava isso como fim do curso —
  reportando "Nenhuma falha detectada". Hoje o sinal de navegação é a aula na URL
  mudar (universal), e `go_to_next_lesson` devolve `'fim'`/`'erro'` separados, pra
  que quebra de navegação entre no resumo em vez de passar por fim normal.
- **Padrão de URL de vídeo casa contra o PATH, nunca contra a URL inteira.** O
  nome do arquivo de vídeo viaja na query string do iframe
  (`&cur=13 - Plano 10k.mp4`), então comparar a URL toda fazia a própria URL do
  embed casar com `.mp4` e ser capturada como se fosse o vídeo — o yt-dlp recebia
  a página do player e respondia "Unsupported URL". Ver `_looks_like_video` em
  `video_grabber.py`. Vale pra qualquer plataforma: o produtor nomear o vídeo com
  a extensão é hábito comum, não exceção.
- **O download do arquivo depende do clique, e isso não tem como fugir.** A API
  lista nome e tamanho dos anexos, mas não a URL — ela é assinada só no clique do
  botão. Então o caminho do arquivo é: API diz o que deve existir, DOM entrega. A
  vantagem é que a divergência entre os dois é detectável, e o código trata como
  falha (nunca como "não tem material"): aba que não aparece, arquivo que a API
  lista mas não está na tela, e byte count diferente do esperado todos geram
  `ERROR` no log e entram no resumo final.
- **O leitor de materiais no DOM continua como fallback** e esse sim depende das
  props internas do React (`materialType` no `__reactProps$…` do `<li>`), com o
  ícone do botão como segunda linha. Só roda se a API falhar — se isso acontecer
  junto de uma mudança no React, o log avisa (`API de materiais indisponível`).
- **Pastas de teste com numeração antiga** ficaram em
  `downloads/Curso nº1 do Brasil de Rocket League!/04 - Conquistando Champion/`:
  `01 - Consistência…` deveria ser `03`, `02 - Mecânicas…` deveria ser `04` e
  `03 - Pressão Ofensiva…` deveria ser `05`. São dos runs feitos antes da
  numeração passar a ler a posição real da sidebar. Os vídeos são válidos, só
  estão na pasta errada — renomear ou apagar e rebaixar, tanto faz.

## 7. Adaptando para outra plataforma

Os seletores em `config.py` são específicos do Hubla. Pra outro site,
inspecione o DOM da aula (F12) e recalibre:

- `TITLE_SELECTOR` / `DESCRIPTION_SELECTOR`: título e bloco de descrição da aula.
- `NEXT_BUTTON_SELECTOR` / `NEXT_BUTTON_DISABLED_CLASS`: controle de "próximo
  conteúdo" — pode ser um botão no overlay do player (como no Hubla) ou um
  botão normal na página. Precisa também de alguma forma de saber quando é a
  última aula (classe desabilitada, botão sumindo, etc.).
- `MODULE_NUMBER_SELECTOR`: onde fica o número do módulo (se a plataforma
  mostrar isso separado do nome do módulo).
- `ATTACHMENT_CARD_SELECTOR` / `ATTACHMENT_FILENAME_SELECTOR`: cards de anexo
  e onde fica o nome do arquivo dentro do card. Servem pro caso simples (Hubla),
  em que cada anexo é um card clicável que dispara o download. Se na plataforma
  nova os materiais ficarem numa aba, misturados com links externos, dois
  seletores não bastam — veja `download_materials` em `hotmart.py`, que é a
  versão desse caso.
- `VIDEO_URL_PATTERNS` e a função `get_video_url_from_dom` em
  `video_grabber.py`: confira se o `<video><source src=...>` já expõe a URL
  do manifest; senão o script cai automaticamente no fallback de sniff de
  rede (`sniff_video_url`).
- `EXTRA_HTTP_HEADERS`: alguns CDNs (Cloudflare Stream incluso) validam
  Referer/Origin da URL assinada — ajuste pro domínio da nova plataforma.
- `description.py`: o conversor de descrição pra markdown foi escrito pro
  editor BlockNote (`.bn-editor`) do Hubla. Se a outra plataforma renderiza a
  descrição como HTML simples, provavelmente é mais fácil trocar por um
  `inner_text()` direto do container de descrição.

## 8. Estrutura de arquivos do projeto

| Arquivo | Papel |
|---|---|
| `main.py` | Orquestra o loop: extrai dados, decide pastas, chama os outros módulos, salva progresso. |
| `config.py` | Todos os seletores e parâmetros ajustáveis, com o perfil por plataforma (`SCRAPER_PLATFORM`) no fim. |
| `description.py` | Converte a descrição da aula (BlockNote, Hubla) pra markdown. |
| `hotmart.py` | Extração específica da Hotmart Club: nome do curso, mapa de módulos, posição da aula, detecção de DRM e de aula sem vídeo, descrição e materiais (arquivos + links). |
| `kiwify.py` | Extração da área de membros atual da Kiwify: mapa e ordem das aulas, descrição, anexos e navegação. |
| `video_grabber.py` | Acha a URL do vídeo (DOM ou sniff de rede) e baixa via yt-dlp. |
| `progress.py` | Grava/lê o log estruturado de progresso por curso (`_progress.jsonl`). |
| `utils.py` | Sanitização de nomes de arquivo/pasta pro Windows. |
