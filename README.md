# Emoji Font Picker

This tool sets the emoji font for your Linux desktop (for example, KDE Plasma).

![Screenshot](docs/screenshot.png)

## Requirements

- Python 3 with PySide6 or PyQt6.
- fontconfig.

You do not need root access.

## Procedure

1. Start the tool:

   ```
   python3 emoji_font_picker.py
   ```

2. Compare the fonts in the list.
3. Select a font.
4. Click **Apply**.
5. Restart your applications.

If a font is not installed, the tool downloads and installs it when you click **Apply**.

To remove your selection, click **Reset to system default**.

## Files

The tool writes only to these locations:

| Location | Contents |
|---|---|
| `~/.config/fontconfig/conf.d/99-emoji-font-picker.conf` | The font selection |
| `~/.local/share/fonts/emoji-font-picker/` | The installed fonts |
| `~/.cache/emoji-font-picker/` | The preview files |

The fonts come from other projects. Their licenses apply.
