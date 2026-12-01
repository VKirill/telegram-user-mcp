---
name: telegram-rich-messages
description: "Compose Telegram Rich Messages (structured posts, reports, tables, collapsible details, formulas, media galleries) in rich Markdown or HTML, and send or edit them as the user through the telegram-user MCP server (telegram_rich_send, telegram_rich_edit). Use for formatted Telegram posts and reports; for reading chats or plain messages use the telegram-user skill."
---

# Telegram Rich Messages (MCP)

A Rich Message is a native Telegram post made of blocks: headings, paragraphs, lists, tables, quotes, collapsible details, formulas, media. You write it in **rich Markdown** (or rich HTML), and Telegram renders it. This is not the old `parse_mode` / MarkdownV2 formatting: **nothing needs escaping**.

Sending uses the `telegram_rich_send` and `telegram_rich_edit` tools of the telegram-user MCP server; see the `telegram-user` skill for the general rules. No path, script or bot token is involved. If the tools are not available, give the user the composed text instead.

## Workflow

1. Decide what the post is: announcement, report, instruction, checklist, gallery.
2. Choose the blocks before writing: heading, short intro, table or list, details, footer.
3. Write rich Markdown. One strong layout beats every feature at once; keep tables narrow for phones.
4. Check it: `telegram_rich_send` with `target: "me"` and without `execute` validates the input only.
5. With the user's permission, send it to Saved Messages (`target: "me"`, `execute: true`) so they see the real rendering, then to the real chat.
6. Fix a sent post with `telegram_rich_edit` (`message_id` from the send result) instead of sending a new one.
7. Report `status`, `message_ids` and the chat. `verified` means Telegram stored it as a rich message.

Statuses: `verified` is done. `partial` means Telegram dropped the end of a too long text. `rejected` means Telegram refused it with an error code and nothing was sent: fix the body and send again. `failed_or_unknown` means the connection broke and the result is unknown: check the chat first, and retry only with the same `random_id` from the answer, so Telegram returns the existing message instead of a duplicate.

## Tool arguments

| Argument | Meaning |
|---|---|
| `target` | `@username`, chat id, or `me`. Any chat the account can write to, including groups and its own channels. A channel post shows the channel as the author. |
| `markdown` / `html` | The body; exactly one of them |
| `reply_to` | Reply to a message id (send only) |
| `silent` | No notification sound (send only) |
| `rtl` | Right-to-left layout |
| `message_id` | Message to replace (edit only) |
| `execute` | `true` really sends; without it only the input is checked |

## Rich Markdown

````markdown
# Heading
## Subheading

Text with **bold**, *italic*, ~~strike~~, ==marked==, `code`, ||spoiler|| and [a link](https://t.me/example).

---

- Item
- [x] Done
- [ ] To do

> Quote with **formatting**

| Metric | Value |
|:--|--:|
| Leads | **42** |

```python
print("code")
```

$$E = mc^2$$

<details open><summary>Open by default</summary>

Collapsible content with Markdown inside. Leave empty lines around it.

</details>

<footer>Prepared by @example</footer>
````

Media is a separate block, by URL:

```markdown
![](https://example.com/photo.jpg "Caption")
![](https://example.com/clip.mp4 "Caption")

<tg-collage>
<img src="https://example.com/one.jpg">
<img src="https://example.com/two.jpg">
<figcaption>Gallery caption</figcaption>
</tg-collage>

<tg-slideshow>
<img src="https://example.com/slide-1.jpg">
<img src="https://example.com/slide-2.jpg">
</tg-slideshow>
```

## Checked on a real account

Every element above rendered as a native block in Saved Messages: headings, all inline styles (bold, italic, strike, marked, code, spoiler, links, inline `$math$`), numbered, nested and task lists, quotes, aligned tables, code blocks, `$$formulas$$`, open and closed details, footer, dividers, rich HTML, `rtl`, `reply_to`, media by URL (photo, video, audio), collages and slideshows. `telegram_rich_edit` also turns an earlier plain text message into a rich one.

## Guardrails

- **Length: about 8 000 characters of text per message** (8 155 were kept, 8 255 were not; markup does not count). Beyond that Telegram silently keeps only what fits and the tool answers `partial` with a warning. Split long reports into several messages, or shorten and fix with `telegram_rich_edit`. A huge body (120 000 characters) is refused outright with `RICH_MESSAGE_MARKDOWN_INVALID`.
- Media must be reachable by a public `https` URL: Telegram fetches it itself. To send a local file, use `telegram_send_file`.
- Do not put secrets or private data from other chats into a post unless the user asked.
