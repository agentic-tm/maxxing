
from email import policy
from email.parser import BytesParser
from pathlib import Path
from bs4 import BeautifulSoup
import re
import unicodedata


# 1. Read the original email
email_path = Path("newsletter.eml")

with email_path.open("rb") as file:
    email_message = BytesParser(
        policy=policy.default
    ).parse(file)


# 2. Get the HTML version of the email
html_part = email_message.get_body(
    preferencelist=("html",)
)

if html_part is None:
    print("No HTML version found.")
else:
    html = html_part.get_content()

    # 3. Parse the HTML
    soup = BeautifulSoup(html, "html.parser")

    # Remove elements that don't contain useful article text
    for element in soup(["script", "style", "head"]):
        element.decompose()

    # 4. Extract readable text
    text = soup.get_text(separator="\n")

    
# 5. Normalize text and remove invisible characters
    text = unicodedata.normalize("NFKC", text)

    text = "".join(
        char for char in text
        if unicodedata.category(char) in ("Cc", "Cf")
        and char in "\n\r\t"
        or unicodedata.category(char) not in ("Cc", "Cf")
    )

# 6. Remove the forwarded-message header
    text = re.sub(
        r"(?is)^.*?---------- Forwarded message ---------\s*",
        "",
        text,
        count=1
    )

# 7. Remove zero-width and other formatting characters
    text = "".join(
        char for char in text
        if unicodedata.category(char) not in ("Cf", "Zl", "Zp")
    )

# 8. Clean up whitespace
    lines = [
        re.sub(r"[ \t]+", " ", line).strip()
        for line in text.splitlines()
    ]

    lines = [line for line in lines if line]

    cleaned_text = "\n".join(lines)


    # 6. Print a preview
    print("Extracted HTML newsletter:")
    print("=" * 60)
    print(cleaned_text[:8000])
    print("=" * 60)
    print("Characters extracted:", len(cleaned_text))
