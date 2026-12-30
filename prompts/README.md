# Instructions for the models

Each `.md` file in this folder, except this one, is an instruction listed in the *Instructions* screen and in the chat settings. The built-in ones exist once in English and once in Italian, and the interface lists those of its own language.

| English | Italian | Use |
| :--- | :--- | :--- |
| `direct-answers` | `risposte-dirette` | General use |
| `programming` | `programmazione` | Code, bugs and security checks |
| `technical-analysis` | `analisi-tecnica` | Compare options, limits and risks |
| `creative-writing` | `scrittura-creativa` | Stories, scenes and dialogue |

## Format

```markdown
---
name: Short name
version: 1.0
recommended_temperature: 0.7
language: en
description: One line that says what it is for
---

The text sent to the model as system instructions.
```

- The file name is the ID: 2 to 64 letters, digits, `_` or `-`.
- `shown_in: en` or `shown_in: it` lists the instruction only in that language of the interface. Without it, the instruction is always listed.
- `recommended_temperature` is returned by `GET /api/prompts`. The web interface does not apply it.
- `direct-answers` and `risposte-dirette` cannot be changed or deleted from the interface: save a copy with another name.
