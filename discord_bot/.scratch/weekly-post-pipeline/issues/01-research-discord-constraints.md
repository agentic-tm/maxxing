# Research: Discord constraints for review and final post

Type: research
Status: resolved
Blocked by: none
Area: shared

## Question

What are the current Discord platform constraints and recommended bot patterns for this weekly Post flow? Retrieve current official Discord and discord.py documentation; do not rely on stale knowledge.

Cover:

1. Presenting 10 candidate news items for human selection:
   - one message with embeds vs 10 messages vs a thread/forum post;
   - components (select menus, buttons, modals) vs reaction emojis;
   - mobile and desktop usability, and what survives a bot restart.
2. Collecting exactly five selections from authorized curators:
   - one curator submitting five choices vs multiple curators voting;
   - component interaction timeouts and persistent views;
   - changing/removing selections, duplicate submissions, and one-submission-per-user enforcement;
   - Discord API limits relevant to select menus, buttons, and modals.
3. Rendering the final five-item post:
   - 2,000-character message limit, embed limits (10 embeds, 6,000 combined characters), threads, and message splitting;
   - mention suppression, link previews, and formatting constraints.
4. Bot implementation constraints:
   - current maintenance status of `discord.py`;
   - required gateway intents for guild messages, reactions, members, and interactions;
   - privileged intents and rate limits;
   - whether slash commands and persistent components are the better fit than reaction events.

Return a concise recommendation matrix with citations. Do not write code or modify files.

## Answer

Researched 2026-11-30 against Discord API v10 and discord.py 2.7.1. The sources use "round"; in this project that maps to a Post.

### Recommendation matrix

| Area | Recommendation | Key constraint |
|---|---|---|
| Review message | One curator-channel message with 10 compact embeds and one persistent string select | 10 embeds max; 6,000 combined embed characters; 2,000 message characters. |
| Selection control | String select with 10 options and `min_values = max_values = 5`; optional My picks and Withdraw buttons | 25 options max; one select per action row; the client enforces five, the server must validate. |
| Ballots | One row per `(post_id, user_id)`, latest submission wins until the deadline | Discord has no once-per-user ballot primitive; enforce it in the app. |
| Curator auth | Re-check the curator role on every component interaction | Interaction member data includes roles; no privileged members intent needed. |
| Final post | One message with a short intro and five embeds, one per item | 10 embeds and 6,000 combined characters fit five items comfortably. |
| Bot runtime | discord.py 2.7.1, no privileged intents, persistent view re-registered in `setup_hook` | The bot must be online while curators interact; handlers do not survive restarts. |
| Mentions and links | `AllowedMentions.none()`, links inside embeds, unique embed URLs | Regular messages parse mentions by default; only five link previews per message. |
| Library | Pin `discord.py>=2.7.1,<3`, run on Python 3.11+ | 2.7.1 is current stable; 2.6+ has the current component API. |
| Avoid | Reactions, 10 separate messages, a forum or thread as the ballot home, modal-first flows | Reactions cannot enforce five or prove authorization; archived threads block interactions; modals are transient. |

### Review message

Use one message in a private curator channel.

- Content: week label, "pick exactly 5", deadline. Keep it under 2,000 characters.
- 10 embeds, one per candidate. Number the title, use a 2 to 3 sentence description, put the source and date in the footer, and set the item URL.
- One action row with a string select. Give it 10 options and set `min_values = max_values = 5`.
- Optional second row with My picks and Withdraw buttons.

Keep the 10 embeds under 6,000 combined characters. If each summary needs more than about 450 characters, split the review into two messages. Use a thread for discussion, not as the ballot location.

Do not set `IS_COMPONENTS_V2`. Legacy components allow content, embeds, and action rows together. Components V2 disables content and embeds, and the flag cannot be removed once set.

### Ballots and authorization

Discord does not enforce one ballot per user. Store a unique `(post_id, user_id)` row and let the latest submission win until the deadline. Audit the interaction ID, user ID, timestamp, action, and picks.

For multiple curators, count how many ballots include each candidate and take the top five. Define quorum and tie-break before implementation. Re-check the curator role on every select or button interaction. Command permissions do not protect component clicks.

### Persistence and uptime

The message, embeds, components, and custom IDs persist on Discord. View callbacks do not. Use explicit custom IDs that include the Post ID, set `View(timeout=None)`, and call `bot.add_view(...)` in `setup_hook` for every open Post. The bot must be online during the review window. A cron process that posts the message and exits cannot collect ballots.

### Final post

Use one message with a short intro and five embeds. Put links in the embed URL and keep raw URLs out of message content. Use `AllowedMentions.none()`. Five embeds at roughly 4,000 to 5,000 characters fit the limits. Split into two messages only if the content exceeds them. A discussion thread is optional, but archived threads block edits, reactions, and application commands.

### Intents and limits

- `Intents.default()` or `Intents(guilds=True)` is enough. Interaction events are not intent-gated. Do not request `GUILD_MEMBERS`, `GUILD_PRESENCES`, or `MESSAGE_CONTENT`.
- Slash commands plus persistent components fit this flow. Reaction events do not.
- Interaction response: 3 seconds initially, 15 minutes for follow-ups.
- Global rate limit: 50 requests per second per bot. Interaction endpoints are exempt from the global limit. IDENTIFY: 1,000 per 24 hours.
- String select: 25 options max. Option label, value, and description are 100 characters each. One select per action row.

### Version notes

- Discord API v10 is current.
- discord.py 2.7.1 is current stable, released 2026-03-03. Components V2 and modal Select and Label arrived in 2.6.0.
- `default_permission` is deprecated in favor of `default_member_permissions`.
- The privileged-intent threshold changed in June 2026 to 10,000 users, with annual reapplication above that.

### Decisions this research does not settle

- One curator or multiple curators.
- Latest-wins or first-wins.
- Quorum and tie-break.
- Review venue and final venue.
- Whether to add a preview or approval step.

### Sources

1. Discord message resource, create message: https://docs.discord.com/developers/resources/message#create-message
2. Discord embed limits: https://docs.discord.com/developers/resources/message#embed-object-embed-limits
3. Discord components reference: https://docs.discord.com/developers/components/reference
4. Discord interactions, receiving and responding: https://docs.discord.com/developers/interactions/receiving-and-responding
5. Discord gateway intents: https://docs.discord.com/developers/events/gateway#gateway-intents
6. Discord rate limits: https://docs.discord.com/developers/topics/rate-limits
7. Discord threads: https://docs.discord.com/developers/topics/threads
8. Discord application commands: https://docs.discord.com/developers/interactions/application-commands
9. Discord link previews: https://docs.discord.com/developers/link-previews/overview#limits
10. discord.py View and persistent views: https://discordpy.readthedocs.io/en/stable/interactions/api.html#discord.ui.View
11. discord.py intents: https://discordpy.readthedocs.io/en/stable/intents.html
12. discord.py package: https://pypi.org/project/discord.py/
13. Discord privileged intent changelog: https://docs.discord.com/developers/change-log#changes-to-privileged-intent-access-for-discord-apps
14. Discord poll resource: https://docs.discord.com/developers/resources/poll
15. Discord API versioning: https://docs.discord.com/developers/reference#api-versioning
