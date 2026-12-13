import argparse
import getpass
import os
import random
import sys

# On Windows, tkinter (used by PySimpleGUI) is DPI-unaware by default and gets
# scaled up by the OS, making fonts and emoji huge on high-DPI displays.
# Declaring DPI awareness before any GUI import prevents this.
if sys.platform == "win32":
    import ctypes

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _load_fonts(dir_path: str):
    """Register bundled Noto Sans fonts with Windows before any tkinter window opens."""
    if sys.platform != "win32":
        return
    import ctypes

    _FR_PRIVATE = 0x10
    fonts_dir = os.path.join(dir_path, "Assets", "Fonts")
    for fname in ("NotoSans-Regular.ttf", "NotoSans-Bold.ttf"):
        path = os.path.join(fonts_dir, fname)
        if os.path.isfile(path):
            ctypes.windll.gdi32.AddFontResourceExW(path, _FR_PRIVATE, 0)


from Core.aoe import AOE_COLOR_NAMES, ZONE_LABELS  # noqa: E402
from Core.game import DEFAULT_SAVE_FILE, Game  # noqa: E402

# When frozen by PyInstaller, default the asset directory to wherever the
# executable lives so Assets/, Maps/ etc. are found next to the binary.
if getattr(sys, "frozen", False):
    _DEFAULT_DIR = os.path.dirname(sys.executable) + os.sep
else:
    _DEFAULT_DIR = "./"

# The player edition is the same program packaged without maps and saves,
# with this (empty) file beside it.  It only connects to a DM's session: the
# launcher shows the connection form alone and DM mode is refused.  This is
# packaging, not protection: what keeps a player from exploring a map is that
# the package holds no maps and no saves.
PLAYER_EDITION_MARKER = "player_edition"


def _is_player_edition(base_dir: str | None = None) -> bool:
    """True if the program was packaged as the player edition."""
    return os.path.isfile(os.path.join(base_dir or _DEFAULT_DIR, PLAYER_EDITION_MARKER))


def _build_parser(player_only: bool = False) -> argparse.ArgumentParser:
    """The command-line parser.  In the player edition the mode defaults to
    ``player`` (``--mode dm`` is refused by ``_parse_args``)."""
    parser = argparse.ArgumentParser(description="Run the D&D Map and Tracker system.")
    parser.add_argument(
        "--mode",
        choices=["dm", "player"],
        default="player" if player_only else "dm",
        help="dm: host a session.  player: connect to a DM's server.",
    )
    parser.add_argument(
        "--dir",
        type=str,
        default=_DEFAULT_DIR,
        help="Base directory for maps, data, and textures.",
    )
    parser.add_argument("--verbose", action="store_true", help="Enable verbose logging.")
    parser.add_argument(
        "--super_verbose", action="store_true", help="Enable extra-verbose logging."
    )
    parser.add_argument(
        "--host", type=str, default=None, help="DM's IP address (--mode player)."
    )
    parser.add_argument(
        "--port", type=int, default=8765, help="WebSocket port (default: 8765)."
    )
    parser.add_argument(
        "--name",
        type=str,
        default=None,
        help="Your character name (--mode player).",
    )
    parser.add_argument(
        "--password",
        type=str,
        default=None,
        help=(
            "Session password. DM: the one players must give (prompted if "
            "omitted, blank = none). Player: the one the DM set, if any."
        ),
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="Skip TLS certificate verification (--mode player).",
    )
    parser.add_argument(
        "--cert",
        type=str,
        default=None,
        help="Path to TLS certificate (--mode dm).",
    )
    parser.add_argument(
        "--key", type=str, default=None, help="Path to TLS private key (--mode dm)."
    )
    return parser


def _parse_args(argv, player_only: bool = False) -> argparse.Namespace:
    """Parse the command line; the player edition refuses to host."""
    parser = _build_parser(player_only)
    args = parser.parse_args(argv)
    if player_only and args.mode == "dm":
        parser.error(
            "this is the player edition of DungeonPy: it connects to a DM's "
            "session and cannot host one. Use the full package to run as DM."
        )
    return args


# Pre-filled DM address in the player dialogs: the usual case while testing
# is a DM running on this same machine.
_DEFAULT_HOST = "127.0.0.1"

def _run_picker_mode(argv):
    """Hidden subcommand used by the frozen binary to host tkinter picker dialogs.
    The map_manager spawns `<exe> --_picker object <dir>` or `<exe> --_picker light`
    so that tkinter runs in a clean process without conflicting with pygame's SDL."""
    import io
    import tkinter as tk
    from tkinter import filedialog, simpledialog

    # Windowed PyInstaller builds set sys.stdout = None (no console).
    # Re-attach to fd 1 so print() reaches the parent's subprocess.PIPE.
    if sys.stdout is None:
        try:
            sys.stdout = io.TextIOWrapper(
                io.open(1, "wb", closefd=False), line_buffering=True
            )
        except Exception:
            pass

    if not argv:
        return
    kind = argv[0]

    if kind == "object":
        objects_dir = argv[1] if len(argv) > 1 else "."
        root = tk.Tk()
        root.withdraw()
        root.lift()
        path = filedialog.askopenfilename(
            title="Select object icon",
            initialdir=objects_dir if os.path.isdir(objects_dir) else ".",
            filetypes=[("Images", "*.png *.jpg *.jpeg *.gif"), ("All files", "*.*")],
        )
        if not path:
            root.destroy()
            return
        w = simpledialog.askinteger(
            "Object width",
            "Width in tiles?",
            initialvalue=1,
            minvalue=1,
            maxvalue=20,
            parent=root,
        )
        h = simpledialog.askinteger(
            "Object height",
            "Height in tiles?",
            initialvalue=1,
            minvalue=1,
            maxvalue=20,
            parent=root,
        )
        root.destroy()
        print(os.path.basename(path))
        print(w or 1)
        print(h or 1)

    elif kind == "aoe":
        root = tk.Tk()
        root.title("Add AoE")
        root.resizable(False, False)
        root.lift()

        shape_var = tk.StringVar(value="sphere")
        size_var = tk.IntVar(value=3)
        ap_var = tk.DoubleVar(value=53.0)
        color_var = tk.StringVar(value="red")

        # Shape
        tk.Label(root, text="Shape:", font=("Arial", 10, "bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", padx=14, pady=(12, 2)
        )
        for i, s in enumerate(("sphere", "cone", "line")):
            tk.Radiobutton(
                root,
                text=s.capitalize(),
                variable=shape_var,
                value=s,
                command=lambda: _aoe_update(),
            ).grid(row=1 + i, column=0, columnspan=2, sticky="w", padx=28)

        # Size
        size_lbl = tk.Label(root, text="Radius (tiles):")
        size_lbl.grid(row=4, column=0, sticky="w", padx=14, pady=(8, 2))
        tk.Spinbox(root, from_=1, to=30, textvariable=size_var, width=5).grid(
            row=4, column=1, sticky="w", padx=4, pady=(8, 2)
        )

        # Aperture (cone only)
        ap_lbl = tk.Label(root, text="Aperture (°):")
        ap_spin = tk.Spinbox(
            root,
            from_=5,
            to=180,
            textvariable=ap_var,
            format="%.1f",
            increment=1.0,
            width=6,
        )

        def _aoe_update():
            s = shape_var.get()
            size_lbl.config(
                text="Radius (tiles):" if s == "sphere" else "Length (tiles):"
            )
            if s == "cone":
                ap_lbl.grid(row=5, column=0, sticky="w", padx=14, pady=(4, 2))
                ap_spin.grid(row=5, column=1, sticky="w", padx=4, pady=(4, 2))
            else:
                ap_lbl.grid_remove()
                ap_spin.grid_remove()

        _aoe_update()

        # Color
        tk.Label(root, text="Color:", font=("Arial", 10, "bold")).grid(
            row=6, column=0, columnspan=2, sticky="w", padx=14, pady=(10, 2)
        )
        # The map passes the colours it offers: plain ones for everyone,
        # plus the Darkness and Magical Light zones for the DM.
        colors = argv[1].split(",") if len(argv) > 1 else list(AOE_COLOR_NAMES)
        for i, c in enumerate(colors):
            label = ZONE_LABELS.get(c, c)
            tk.Radiobutton(root, text=label, variable=color_var, value=c).grid(
                row=7 + i, column=0, columnspan=2, sticky="w", padx=28
            )

        result = {}

        def _ok():
            try:
                sz = int(size_var.get())
            except (tk.TclError, ValueError):
                sz = 3
            sz = max(1, min(30, sz))
            ap = 0.0
            if shape_var.get() == "cone":
                try:
                    ap = float(ap_var.get())
                except (tk.TclError, ValueError):
                    ap = 53.0
                ap = max(5.0, min(180.0, ap))
            result["shape"] = shape_var.get()
            result["size"] = sz
            result["aperture"] = ap
            result["color"] = color_var.get()
            root.destroy()

        tk.Button(root, text="Place", width=10, command=_ok).grid(
            row=7 + len(colors), column=0, columnspan=2, pady=(10, 12)
        )

        root.bind("<Return>", lambda e: _ok())
        root.mainloop()
        if not result:
            return
        print(result["shape"])
        print(result["size"])
        print(result["aperture"])
        print(result["color"])

    elif kind == "light":
        root = tk.Tk()
        root.withdraw()
        root.lift()
        r = simpledialog.askinteger(
            "Light radius",
            "Radius in tiles?",
            initialvalue=4,
            minvalue=1,
            maxvalue=20,
            parent=root,
        )
        if not r:
            root.destroy()
            return
        dlg = tk.Toplevel(root)
        dlg.title("Light settings")
        dlg.resizable(False, False)
        tk.Label(dlg, text="Color:").pack(padx=10, pady=(10, 2))
        color_var = tk.StringVar(value="warm")
        for c in ("warm", "cool", "white", "red", "green", "blue", "black"):
            tk.Radiobutton(dlg, text=c, variable=color_var, value=c).pack(
                anchor="w", padx=20
            )
        tk.Label(dlg, text="Intensity:").pack(padx=10, pady=(8, 2))
        alpha_var = tk.IntVar(value=60)
        tk.Scale(
            dlg, from_=0, to=255, orient="horizontal", variable=alpha_var, length=180
        ).pack(padx=10)
        tk.Button(dlg, text="OK", command=dlg.destroy).pack(pady=8)
        dlg.grab_set()
        root.wait_window(dlg)
        root.destroy()
        print(r)
        print(color_var.get())
        print(alpha_var.get())

    elif kind == "token_composer":
        assets_dir = argv[1] if len(argv) > 1 else "."
        color = argv[2] if len(argv) > 2 else "#FFD700"
        lock_color = (argv[3] == "1") if len(argv) > 3 else False
        output_dir = os.path.join(assets_dir, "Combatants")
        from Tools.token_composer import TokenComposer
        TokenComposer(
            preset_color=color,
            lock_color=lock_color,
            assets_dir=assets_dir,
            output_dir=output_dir,
        ).mainloop()


def _run_launcher(player_only: bool = False) -> argparse.Namespace | None:
    """Show the startup dialog. Returns a populated Namespace or None if cancelled.

    Normally it asks for the mode (DM or player) and shows that mode's fields.
    With *player_only* (the player edition) there is no choice to make: only
    the connection form is shown.
    """
    import PySimpleGUI as sg

    _prev_theme = sg.theme()
    sg.theme("DarkGrey13")

    savegames_dir = os.path.join(_DEFAULT_DIR, "Savegames")
    # The example save is offered as the file to load, if it is there.
    default_save = os.path.abspath(os.path.join(_DEFAULT_DIR, DEFAULT_SAVE_FILE))
    if not os.path.isfile(default_save):
        default_save = ""

    dm_fields = [
        [
            sg.Radio(
                "Start a new game",
                "GAME",
                key="-NEW_GAME-",
                default=True,
                enable_events=True,
            )
        ],
        [
            sg.Radio(
                "Load a previous game",
                "GAME",
                key="-LOAD_GAME-",
                default=False,
                enable_events=True,
            )
        ],
        [
            sg.Column(
                [
                    [
                        sg.Input(
                            default_save,
                            key="-LOAD_PATH-",
                            size=(22, 1),
                            disabled=True,
                            # Read-only, but coloured like any other input: tk's
                            # own read-only background is a light grey on which
                            # this theme's light text cannot be read.
                            disabled_readonly_background_color=sg.theme_input_background_color(),
                            disabled_readonly_text_color=sg.theme_input_text_color(),
                        ),
                        sg.Button("Browse", key="-BROWSE-", size=(6, 1)),
                    ],
                ],
                key="-LOAD_ROW-",
                visible=False,
                pad=(0, (0, 4)),
            )
        ],
        [
            sg.Text("Password:", size=(12, 1)),
            sg.Input("", key="-DM_PASS-", password_char="*", size=(24, 1)),
        ],
        [
            sg.Text(
                "Players must enter it to join. Blank: anyone can join.",
                font=("Arial", 9),
                text_color="gray",
                pad=(0, (0, 4)),
            )
        ],
    ]
    player_fields = [
        [sg.Text("Your name:", size=(12, 1)), sg.Input("", key="-NAME-", size=(24, 1))],
        [
            sg.Text("DM address:", size=(12, 1)),
            sg.Input(_DEFAULT_HOST, key="-HOST-", size=(24, 1)),
        ],
        [
            sg.Text("Password:", size=(12, 1)),
            sg.Input("", key="-PLAYER_PASS-", password_char="*", size=(24, 1)),
        ],
        [
            sg.Text(
                "Only if the DM set one.",
                font=("Arial", 9),
                text_color="gray",
                pad=(0, (0, 4)),
            )
        ],
        [
            sg.Checkbox(
                "Skip TLS verification", key="-INSECURE-", default=True, pad=(0, (4, 0))
            )
        ],
        [
            sg.Text(
                "Your color and icon will be chosen after connecting\n"
                "(or restored automatically for returning characters).",
                font=("Arial", 9),
                text_color="gray",
                pad=(0, (4, 0)),
            )
        ],
    ]

    if player_only:
        mode_rows = [
            [sg.Text("Connect to your DM's session", pad=(0, (8, 8)))],
            [sg.Column(player_fields, key="-PLAYER_COL-", pad=(0, (8, 0)))],
        ]
    else:
        mode_rows = [
            [
                sg.Radio(
                    "Dungeon Master",
                    "MODE",
                    key="-MODE_DM-",
                    default=True,
                    enable_events=True,
                    pad=(0, (10, 2)),
                )
            ],
            [
                sg.Radio(
                    "Player",
                    "MODE",
                    key="-MODE_PLAYER-",
                    enable_events=True,
                    pad=(0, (2, 10)),
                )
            ],
            [sg.HorizontalSeparator()],
            [sg.Column(dm_fields, key="-DM_COL-", visible=True, pad=(0, (8, 0)))],
            [
                sg.Column(
                    player_fields, key="-PLAYER_COL-", visible=False, pad=(0, (8, 0))
                )
            ],
        ]

    title = "DungeonPy — Player" if player_only else "DungeonPy"
    layout = [
        [sg.Text(title, font=("Arial", 16, "bold"), pad=(0, (0, 8)))],
        [sg.HorizontalSeparator()],
        *mode_rows,
        [sg.HorizontalSeparator()],
        [
            sg.Push(),
            sg.Button("Launch", size=(10, 1), bind_return_key=True),
            sg.Button("Quit", size=(10, 1)),
            sg.Push(),
        ],
    ]

    window = sg.Window("DungeonPy", layout, margins=(28, 20), finalize=True)

    def _show_path_end(window):
        """Scroll the load-path field to its end: the file name is what
        matters, and the field is too narrow for a whole path."""
        window.refresh()  # the field must be laid out before it can scroll
        window["-LOAD_PATH-"].Widget.xview_moveto(1)

    while True:
        event, values = window.read()

        if event in (sg.WIN_CLOSED, "Quit"):
            window.close()
            return None

        if event == "-MODE_DM-":
            window["-DM_COL-"].update(visible=True)
            window["-PLAYER_COL-"].update(visible=False)

        elif event == "-MODE_PLAYER-":
            window["-DM_COL-"].update(visible=False)
            window["-PLAYER_COL-"].update(visible=True)

        elif event == "-NEW_GAME-":
            window["-LOAD_ROW-"].update(visible=False)

        elif event == "-LOAD_GAME-":
            window["-LOAD_ROW-"].update(visible=True)
            _show_path_end(window)

        elif event == "-BROWSE-":
            path = sg.popup_get_file(
                "Select save file",
                file_types=(("Save Files", "*.json"), ("All files", "*.*")),
                initial_folder=savegames_dir
                if os.path.isdir(savegames_dir)
                else _DEFAULT_DIR,
                no_window=True,
            )
            if path:
                window["-LOAD_PATH-"].update(path)
                _show_path_end(window)

        elif event == "Launch":
            if player_only or values["-MODE_PLAYER-"]:
                name = values["-NAME-"].strip()
                host = values["-HOST-"].strip()
                if not name or not host:
                    sg.popup_error(
                        "Name and DM address are required.", title="DungeonPy"
                    )
                    continue
            if (
                values.get("-MODE_DM-")
                and values.get("-LOAD_GAME-")
                and not (values.get("-LOAD_PATH-") or "").strip()
            ):
                sg.popup_error("Please select a save file to load.", title="DungeonPy")
                continue
            break

    window.close()
    sg.theme(_prev_theme)

    args = argparse.Namespace(
        dir=_DEFAULT_DIR,
        verbose=False,
        super_verbose=False,
        port=8765,
        cert=None,
        key=None,
    )

    if values.get("-MODE_DM-") and not player_only:
        args.mode = "dm"
        args.host = None
        args.password = values["-DM_PASS-"].strip() or None
        args.name = None
        args.insecure = False
        load_path = (values.get("-LOAD_PATH-") or "").strip()
        if values.get("-LOAD_GAME-") and load_path:
            args.load_path = load_path  # explicit file to load
        else:
            args.load_path = False  # explicit new game — load nothing
    else:
        args.mode = "player"
        args.name = values["-NAME-"].strip()
        args.host = values["-HOST-"].strip()
        args.insecure = values["-INSECURE-"]
        args.password = values["-PLAYER_PASS-"].strip() or None
        args.load_path = None

    return args


def main():
    # Hidden picker mode — must be checked before argparse so unknown flags don't abort.
    if len(sys.argv) >= 2 and sys.argv[1] == "--_picker":
        _run_picker_mode(sys.argv[2:])
        return

    # No arguments → show the graphical launcher.
    if len(sys.argv) == 1:
        _load_fonts(_DEFAULT_DIR)
        args = _run_launcher(player_only=_is_player_edition())
        if args is None:
            return
    else:
        args = _parse_args(sys.argv[1:], player_only=_is_player_edition())
        _load_fonts(args.dir)

        # DM: prompt for password if not provided on the command line.
        if args.mode == "dm" and args.password is None:
            args.password = getpass.getpass(
                "[DungeonPy] DM password (leave blank to disable): "
            )
            if not args.password:
                args.password = None

        # Player: show connection dialog if --name or --host are missing.
        if args.mode == "player" and (not args.name or not args.host):
            import PySimpleGUI as sg

            sg.theme("DarkGrey13")
            layout = [
                [
                    sg.Text(
                        "DungeonPy — Connect",
                        font=("Arial", 14, "bold"),
                        pad=(0, (0, 12)),
                    )
                ],
                [
                    sg.Text("Your name:", size=(10, 1)),
                    sg.Input(args.name or "", key="-NAME-", size=(28, 1)),
                ],
                [
                    sg.Text("DM address:", size=(10, 1)),
                    sg.Input(args.host or _DEFAULT_HOST, key="-HOST-", size=(28, 1)),
                ],
                [
                    sg.Text("Password:", size=(10, 1)),
                    sg.Input(
                        args.password or "",
                        key="-PASS-",
                        password_char="*",
                        size=(28, 1),
                    ),
                ],
                [
                    sg.Text(
                        "Only if the DM set one.",
                        font=("Arial", 9),
                        text_color="gray",
                    )
                ],
                [
                    sg.Checkbox(
                        "Skip TLS verification",
                        key="-INSECURE-",
                        default=args.insecure,
                        pad=(0, (8, 0)),
                    )
                ],
                [
                    sg.Push(),
                    sg.Button("Connect", size=(10, 1), bind_return_key=True),
                    sg.Button("Cancel", size=(10, 1)),
                    sg.Push(),
                ],
            ]
            window = sg.Window("DungeonPy", layout, margins=(24, 20), finalize=True)
            event, values = window.read()
            window.close()
            if event in (sg.WIN_CLOSED, "Cancel"):
                sys.exit(0)
            args.name = values["-NAME-"].strip()
            args.host = values["-HOST-"].strip()
            args.insecure = values["-INSECURE-"]
            args.password = values["-PASS-"].strip() or None
            if not args.name or not args.host:
                sg.popup_error("Name and DM address are required.", title="DungeonPy")
                sys.exit(1)

    game = Game(
        dir_path=args.dir,
        mode=args.mode,
        verbose=args.verbose,
        super_verbose=args.super_verbose,
        host=args.host,
        port=args.port,
        player_name=args.name,
        password=args.password,
        insecure=args.insecure,
        cert=args.cert,
        key=args.key,
        load_path=getattr(args, "load_path", None),
    )
    game.run()


if __name__ == "__main__":
    main()
