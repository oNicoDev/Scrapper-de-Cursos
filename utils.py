import re


def sanitize_filename(name: str) -> str:
    """Remove caracteres inválidos para nome de arquivo/pasta no Windows."""
    name = name.strip()
    name = re.sub(r'[\\/:*?"<>|]', "", name)
    name = re.sub(r"\s+", " ", name)
    name = name[:150].strip()
    # Windows normaliza silenciosamente pontos/espaços finais, o que causa
    # nomes de pasta que não batem com o que o Python escreveu (ex: yt-dlp
    # gerando "titulo..mp4" a partir de um título terminado em ".").
    name = name.rstrip(" .")
    return name or "aula_sem_titulo"
