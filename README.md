# Backup offline de curso

Script que abre uma aula já carregada no seu Chrome, extrai título/descrição,
baixa o vídeo e os anexos, e avança automaticamente pra próxima aula — criando
uma cópia local organizada por curso/módulo/aula.

Suporta **Hubla** (app.hub.la) e **Hotmart Club** (hotmart.com/…/club/…). A
Hubla é o padrão; pra Hotmart, defina a variável de ambiente antes de rodar:

```
$env:SCRAPER_PLATFORM = "hotmart"
python main.py
```

Pra uma terceira plataforma, veja "Adaptando para outra plataforma" no fim
deste documento.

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

O script vai processar a aula aberta, avançar automaticamente pra próxima
(usando o botão de "próximo conteúdo" do player) e repetir até acabar o curso
ou até o botão de próxima aula ficar desabilitado.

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

- **Anexos na Hotmart nunca foram testados.** Nenhuma aula inspecionada durante
  a adaptação tinha material, então `ATTACHMENT_CARD_SELECTOR` /
  `ATTACHMENT_FILENAME_SELECTOR` no perfil Hotmart são placeholders que casam
  com nada **de propósito** — não são seletores quebrados. Os materiais devem
  aparecer como uma aba extra ao lado de "Descrição" em `#lesson-tabs`; quando
  aparecer uma aula com anexo, é só mapear a aba e preencher os dois seletores.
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
  e onde fica o nome do arquivo dentro do card.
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
| `hotmart.py` | Extração específica da Hotmart Club: nome do curso, mapa de módulos, posição da aula, detecção de DRM e descrição. |
| `video_grabber.py` | Acha a URL do vídeo (DOM ou sniff de rede) e baixa via yt-dlp. |
| `progress.py` | Grava/lê o log estruturado de progresso por curso (`_progress.jsonl`). |
| `utils.py` | Sanitização de nomes de arquivo/pasta pro Windows. |
