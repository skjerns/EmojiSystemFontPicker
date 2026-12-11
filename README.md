# Emoji System Font Picker

This tool sets the emoji font for your Linux desktop. It works with all desktops that use fontconfig (KDE Plasma, GNOME, Xfce and others).

![Screenshot](docs/screenshot.png)

## Requirements

- Python 3.9 or later.
- PyQt6 or PySide6.
- fontconfig.

You do not need root access to use the tool. You need root access only to install the packages.

| Distribution | Command |
|---|---|
| Arch Linux | `sudo pacman -S python-pyqt6 fontconfig` |
| Debian 13, Ubuntu 24.04 | `sudo apt install python3-pyqt6 qt6-qpa-plugins fontconfig` |
| Fedora | `sudo dnf install python3-pyqt6 fontconfig` |
| openSUSE | `sudo zypper install python3-PyQt6 fontconfig` |
| All (without root) | `pip install --user PySide6` |

Qt 6.5 or later is necessary to show the previews of the Microsoft Fluent and OpenMoji fonts.

## Procedure

1. Start the tool:

   ```
   python3 emoji_system_font_picker.py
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

## License

This tool has the GNU General Public License v3.0 or later. Refer to [LICENSE](LICENSE).

The fonts come from other projects. Their licenses apply.
