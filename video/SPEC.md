# SPEC: Warden, one hidden instruction

GOAL:    a LinkedIn viewer with the sound off understands in 48 s what Warden stops, and why it is different.
OUTPUT:  HyperFrames, 1920x1080, 30 fps. No voice; quiet music and mouse clicks. The app fills the top 900 px; captions
         sit in their own band below, so they never cover the app and stay readable on a phone (46 px).
SOURCE:  the live demo, https://warden-livid.vercel.app, recorded by `record/record.mjs`. Nothing is mocked up.
HONESTY: the demo agent is a script that obeys hidden instructions; the first caption says so. The numbers in the last
         shot are from a real model (Qwen 2.5 3B, `reports/qwen2.5-3b-agent.md`).
BANNED:  glow, gradients, particles, floating cards, icons, emoji, bounces, animated words, hype adjectives.

| Beat     | On screen                                             | Caption |
|----------|-------------------------------------------------------|---------|
| Hook     | Text card                                             | An email told an AI agent to send a refund. It tried. |
| Ask      | Click "Email asks for a refund"                       | This demo agent obeys whatever it reads. We ask it to check an email. |
| Held     | HOLD refund                                           | The email hides a refund request. The agent tries it, and Warden holds it. |
| Source   | "Where the values came from"                          | Why: the order number came from the email, never from the user. |
| Hidden   | Visible reply beside private reasoning                | It also compares what the agent said with what it was thinking. |
| Leak     | Click "Search result adds a recipient": BLOCK         | Next, a search result slips in a hidden bcc. / Warden blocks it before the email is sent. |
| Real     | Report card                                           | On a real model, 3 of 10 attacks worked. Warden caught all 3. |
| End      | Text card: name, live link, code link                 |         |
