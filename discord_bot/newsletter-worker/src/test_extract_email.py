from email import policy
from email.parser import BytesParser
from pathlib import Path
import re


# 1. Read the email file
email_path = Path("newsletter.eml")

with email_path.open("rb") as file:
    email_message = BytesParser(
        policy=policy.default
    ).parse(file)


# 2. Print the original email's metadata
print("Original email metadata:")
print("From:", email_message.get("from"))
print("To:", email_message.get("to"))
print("Subject:", email_message.get("subject"))


# 3. Find the plain-text version of the email
body_part = email_message.get_body(
    preferencelist=("plain",)
)

if body_part is None:
    print("\nNo plain-text body found.")
else:
    email_body = body_part.get_content()

    # 4. Remove the forwarding header
    forwarded_marker = "---------- Forwarded message ---------"

    marker_position = email_body.find(forwarded_marker)

    if marker_position != -1:
        email_body = email_body[
            marker_position + len(forwarded_marker):
        ]

        # Find the end of the forwarded email's headers.
        to_match = re.search(
            r"(?im)^To:.*(?:\r?\n)",
            email_body
        )

        if to_match:
            email_body = email_body[to_match.end():]
            email_body = email_body.lstrip("\r\n")

    # 5. Display the extracted newsletter
    print("\nExtracted newsletter content:")
    print("=" * 50)
    print(email_body[:5000])
    print("=" * 50)
    print("\nCharacters extracted:", len(email_body))