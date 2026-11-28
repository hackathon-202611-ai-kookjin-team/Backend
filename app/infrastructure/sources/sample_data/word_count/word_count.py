"""과제 3: 텍스트 파일의 단어 빈도를 세어 상위 N개를 출력한다.

사용법: python word_count.py <파일 경로> [상위 개수]
"""

import string
import sys

STOPWORDS = {"the", "a", "an", "and", "of", "to", "in", "is", "it"}


def read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def normalize(word):
    word = word.strip(string.punctuation)
    return word.lower()


def count_words(text):
    counts = {}
    for raw in text.split():
        word = normalize(raw)
        if not word:
            continue
        if word in STOPWORDS:
            continue
        counts[word] = counts.get(word, 0) + 1
    return counts


def top_n(counts, n):
    ranked = sorted(counts.items(), key=lambda item: item[1], reverse=True)
    return ranked[:n]


def format_report(ranked):
    lines = []
    for rank, (word, count) in enumerate(ranked, start=1):
        lines.append(f"{rank:>2}. {word:<15} {count}")
    return "\n".join(lines)


def main(argv):
    if len(argv) < 2:
        print("사용법: python word_count.py <파일 경로> [상위 개수]")
        return 1
    path = argv[1]
    n = int(argv[2]) if len(argv) > 2 else 10
    try:
        text = read_text(path)
    except FileNotFoundError:
        print(f"파일을 찾을 수 없습니다: {path}")
        return 1
    counts = count_words(text)
    print(format_report(top_n(counts, n)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
