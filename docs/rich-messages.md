[← Tools](tools.md) · [Back to README](../README.md) · [Exporting a Chat →](export.md)

# Rich Messages

`telegram_rich_send` sends a native Telegram Rich Message: the body is rich Markdown (`markdown`) or rich HTML (`html`), and Telegram itself renders it. This is not the old `parse_mode` formatting, so there is nothing to escape.

```markdown
# Weekly report

Revenue **+12%**, see the table.

| Metric | Value |
|:--|--:|
| Leads | **42** |

<details><summary>Details</summary>

Collapsible text with *formatting*.

</details>
```

Supported: headings, **bold**, *italic*, ~~strike~~, ==marked==, `code`, `||spoiler||`, links, lists, task lists, quotes, tables, code blocks, `$$formulas$$`, dividers, `<details>`, `<footer>`, media by URL (`![](https://...)`) and `<tg-collage>` / `<tg-slideshow>` galleries. Without `execute: true` the tool only checks the input. After sending it reads the message back and reports `verified` when Telegram stored it as a rich message. A refusal by Telegram comes back as `rejected` with its error code; a broken connection as `failed_or_unknown` with the `random_id`, and a retry with that `random_id` returns the existing message instead of a duplicate. `telegram_rich_edit` replaces the body of an earlier message by `message_id`, including turning a plain text message into a rich one.

Reading works too: `telegram_history`, `telegram_search` and `telegram_export` put the readable text of a rich message into `text`, and `telegram_download` / `telegram_export` save the photos, videos and audio embedded in it. Long posts: Telegram apps show about the first **8 000 characters** (measured: 8 155 shown in full, 8 255 not) and the rest behind "Show more". Telegram delivers such a message cut, so the server fetches the whole one with `messages.getRichMessage`: history, download, export and the send readback see the full text, and the send answer marks it `collapsed`. The hard limit is **32 768 characters of text** (measured: 32 736 accepted, 32 791 refused with `RICH_MESSAGE_TEXT_TOO_LONG`; a 69 000-character body got `RICH_MESSAGE_MARKDOWN_INVALID`).

Plain `telegram_post` text understands simpler formatting: `**bold**`, `__italic__`, `~~strike~~`, `` `code` ``, code blocks and `[text](url)`.

## See Also

- [Tools](tools.md) — Every tool, targets, files, scheduling, transcription, skills
- [Exporting a Chat](export.md) — Background full-chat export and result.json format
