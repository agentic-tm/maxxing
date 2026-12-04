# Bot: Final post rendering and publish recovery

Type: grilling
Status: resolved. Contract update: 2026-12-04 (see the end of this file).
Blocked by: 01, 06
Area: bot

## Question

Define how the generated body becomes the final Discord post and how publishing recovers from failure.

Decide:

- Rendering:
  - single message vs five embeds vs thread;
  - formatting, emoji, headers, links, and line breaks;
  - mention suppression and link previews.
- Limit handling: enforce 2,000 characters / 6,000 combined embed characters; trim summaries or split messages. Which items are preserved if trimming?
- Preview/approval: show the generated body in the admin channel and require a publish action, or publish immediately? Proposed: preview then explicit publish.
- Publish target: channel ID, permissions, and whether the message is pinned/cross-posted.
- Idempotency:
  - Discord post succeeds but the API publish call fails;
  - API call retried after a timeout;
  - bot restarts mid-publish;
  - avoiding duplicate public posts.
- Recovery: reuse the persisted body, edit the existing message, or repost with a nonce.
- Store final Discord message ID, channel ID, published timestamp, and who approved.
- Error reporting to the admin channel and operator.

## Answer

### Layout

One message in the publish channel.

- Message content is the custom generated body.
- One embed per selected item, one to five embeds total.
- Embed title links to the item URL.
- Embed description is the item blurb when present, otherwise `summary_snapshot`.
- Embed footer carries source, date, and tags.
- No AI rank or reason appears in the final post.
- No thread and no forum post in v1.

### Limits

- Message content stays under 2,000 characters.
- One to five embeds stay under 6,000 combined characters.
- The body generator already caps the total at `POST_BODY_TOTAL_MAX_CHARS`.
- If content exceeds the limit, trim the intro first.
- If an embed exceeds the limit, trim the item description at a word boundary.
- Do not split a single item across messages. Do not drop an item silently.

### Channel and mentions

- Publish to `DISCORD_PUBLISH_CHANNEL_ID`.
- Use a normal channel with replies enabled. No thread or forum in v1.
- Use `AllowedMentions.none()`.
- Do not ping users, roles, or everyone.
- Links live in embed titles and descriptions. No raw URLs in the message content.

### Preview and approval

- Preview goes to the admin channel.
- Include the Post ID in the preview message footer so an admin can recover the Post after a restart.
- Preview buttons: Approve, Regenerate, Cancel. Role-gated.
- Approve publishes. Regenerate calls `POST /posts/{id}/body` and edits the preview. Cancel cancels the Post.
- The final post uses the persisted body. The bot does not rewrite content.

### Publish and recovery

- Publish sends the Discord message, then calls `POST /posts/{id}/publish` with the message ID and channel ID.
- Retry the API call on network errors and 5xx responses.
- The publish endpoint is idempotent by message ID and channel ID.
- If the bot crashes between the Discord send and the API call, an admin attaches the existing Post ID and message ID with `/post recover publish <post_id> <message_id>`.
- Store `published_message_id`, `published_channel_id`, and `published_at` on the Post. Record the approver in the `published` event through `X-Actor-Id`.
- Publish errors go to the admin channel with the Post ID and the failing step.

### Team review

These are the v1 defaults. The team can revisit the layout, channel behavior, and mention policy. The options are recorded in `docs/open-questions.md`.

### Consequences

- The final post is one message with a custom body and one embed per item.
- One to five embeds are supported.
- The channel stays a normal channel with replies.
- No mentions are sent.
- Publishing is preview-first and recoverable after a crash.

## Contract update (2026-12-04)

- `POST /publish` accepts `message_id` and `channel_id` only. The backend owns the rendered body.
- Publish is idempotent by message ID and channel ID. A different pair returns `409 already_published`.
- There is no separate recovery endpoint. `/post recover publish` retries `POST /publish` with the existing IDs.
- The approver is recorded in the `published` event through `X-Actor-Id`. The event timestamp is the approval time.
- The recovery command uses the Post ID and message ID because the publish route is `/posts/{id}/publish`.
- Link: [weekly-post-api.md](../../../docs/weekly-post-api.md).
