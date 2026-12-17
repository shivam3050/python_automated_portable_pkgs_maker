
import os
import io
import platform
import tempfile
import threading
import contextlib
from datetime import datetime
from tkinter import (Tk, Canvas, Button, Frame, Label, Entry, StringVar,
                     filedialog, messagebox)
from PIL import Image, ImageDraw, ImageOps, ImageTk
import PyInstaller.__main__

OS_NAME = platform.system()
IS_WINDOWS = OS_NAME == "Windows"
IS_MAC = OS_NAME == "Darwin"

ICON_CANVAS_SIZE = 512   # final square icon size (power of two; ICNS needs this)
VIEW_SIZE = 360          # size of the crop preview area inside the window


# =====================================================================
# ICON HELPERS
# =====================================================================
def draw_default_icon():
    """
    Default icon, used when the user does not pick an image.

    NOTE FOR ANYONE (OR ANY AI) MODIFYING THE DEFAULT DESIGN:
    - Draw only on a square transparent RGBA canvas of ICON_CANVAS_SIZE.
    - Write coordinates on a 256x256 grid and multiply by `s`.
    - Keep the area outside the shape transparent (0, 0, 0, 0).
    - Must return a PIL image.
    """
    size = ICON_CANVAS_SIZE
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    s = size / 256

    d.rounded_rectangle((8 * s, 8 * s, (256 - 8) * s, (256 - 8) * s),
                        radius=55 * s, fill=(67, 160, 71, 255))
    white = (255, 255, 255, 255)
    up = [(85, 60), (125, 115), (100, 115), (100, 190), (70, 190), (70, 115), (45, 115)]
    down = [(171, 196), (211, 141), (186, 141), (186, 66), (156, 66), (156, 141), (131, 141)]
    d.polygon([(x * s, y * s) for x, y in up], fill=white)
    d.polygon([(x * s, y * s) for x, y in down], fill=white)
    return img


def save_icon_file(img, base_dir):
    """
    Saves `img` as the icon file and returns its path.

    NOTE FOR ANYONE (OR ANY AI) MODIFYING THIS FUNCTION:
    - `img` must be a square RGBA PIL image (ICON_CANVAS_SIZE x ICON_CANVAS_SIZE).
    - Extension must be .icns on Mac and .ico elsewhere; ICO sizes must never
      exceed the canvas size.
    - Must always return the saved file path (used by PyInstaller --icon).
    """
    if IS_MAC:
        path = os.path.join(base_dir, "app_icon.icns")
        img.save(path, format="ICNS")
    else:
        path = os.path.join(base_dir, "app_icon.ico")
        img.save(path, format="ICO",
                 sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
    return path


def clean_file_name(name, fallback):
    """Removes characters that are invalid in file names. Never returns empty."""
    cleaned = "".join(c for c in name if c not in '<>:"/\\|?*').strip().strip(".")
    return cleaned or fallback


# =====================================================================
# MAIN WINDOW
# =====================================================================
class BuilderApp:
    def __init__(self, root):
        self.root = root
        root.title("Python to App Builder")
        root.attributes("-topmost", True)
        root.resizable(False, False)

        self.script_var = StringVar()
        self.name_var = StringVar()
        self.status_var = StringVar(value="Ready.")

        # Crop state
        self.src_img = None          # original image chosen by the user
        self.scale = 1.0             # view scale (view = original * scale)
        self.ox = 0                  # image offset inside canvas (centering)
        self.oy = 0
        self.view_w = 0
        self.view_h = 0
        self.box = None              # [x1, y1, x2, y2] in canvas coordinates
        self.photo = None            # keep reference to avoid garbage collection
        self.start = {"x": 0, "y": 0}

        self.worker = None
        self.result = {}

        pad = {"padx": 8, "pady": 4}

        # ---------- Row 1: Python file ----------
        row1 = Frame(root)
        row1.pack(fill="x", **pad)
        Label(row1, text="Python file:", width=12, anchor="w").pack(side="left")
        Entry(row1, textvariable=self.script_var, width=40).pack(side="left", padx=4)
        Button(row1, text="Browse", command=self.browse_script).pack(side="left")

        # ---------- Row 2: App name ----------
        row2 = Frame(root)
        row2.pack(fill="x", **pad)
        Label(row2, text="App name:", width=12, anchor="w").pack(side="left")
        Entry(row2, textvariable=self.name_var, width=40).pack(side="left", padx=4)

        # ---------- Row 3: Icon image ----------
        row3 = Frame(root)
        row3.pack(fill="x", **pad)
        Label(row3, text="Icon image:", width=12, anchor="w").pack(side="left")
        Button(row3, text="Choose Image", command=self.browse_image).pack(side="left", padx=4)
        Button(row3, text="Use Default Icon", command=self.reset_icon).pack(side="left")

        # ---------- Crop / preview area ----------
        self.hint_label = Label(root, text="")
        self.hint_label.pack(pady=(6, 0))
        self.canvas = Canvas(root, width=VIEW_SIZE, height=VIEW_SIZE,
                             bg="#dddddd", highlightthickness=1,
                             highlightbackground="gray", cursor="arrow")
        self.canvas.pack(padx=8, pady=6)
        self.canvas.bind("<ButtonPress-1>", self.on_press)
        self.canvas.bind("<B1-Motion>", self.on_drag)

        # ---------- Build button + status ----------
        self.build_btn = Button(root, text="Build App", command=self.start_build,
                                font=("Segoe UI", 11, "bold"))
        self.build_btn.pack(fill="x", padx=8, pady=4)
        Label(root, textvariable=self.status_var, wraplength=VIEW_SIZE + 40,
              justify="left", fg="blue").pack(padx=8, pady=(0, 8))

        self.reset_icon()

    # ------------------------------------------------------------------
    # File pickers
    # ------------------------------------------------------------------
    def browse_script(self):
        path = filedialog.askopenfilename(title="Select Python file",
                                          filetypes=[("Python files", "*.py")],
                                          parent=self.root)
        if path:
            self.script_var.set(path)
            # Default app name = file name (user can edit it)
            self.name_var.set(os.path.splitext(os.path.basename(path))[0])

    def browse_image(self):
        path = filedialog.askopenfilename(
            title="Select an image for the icon",
            parent=self.root,
            filetypes=[
                ("Images", ("*.png", "*.jpg", "*.jpeg", "*.bmp", "*.gif",
                            "*.webp", "*.tif", "*.tiff", "*.ico")),
                ("All files", "*.*"),
            ],
        )
        if not path:
            return
        try:
            img = Image.open(path)
            img = ImageOps.exif_transpose(img)   # fix phone photo rotation
            img = img.convert("RGBA")
        except Exception as e:
            messagebox.showerror("Error", f"Could not open image:\n{e}", parent=self.root)
            return
        self.src_img = img
        self.show_source_image()

    # ------------------------------------------------------------------
    # Canvas: show image + square crop selection
    # NOTE FOR ANYONE (OR ANY AI) MODIFYING THE CROP LOGIC:
    # - The crop must stay SQUARE (icons are 1:1).
    # - Canvas coordinates must be converted back to ORIGINAL image coordinates
    #   using (x - offset) / scale before cropping (see get_icon_image).
    # ------------------------------------------------------------------
    def show_source_image(self):
        img = self.src_img
        self.scale = min(VIEW_SIZE / img.width, VIEW_SIZE / img.height, 1)
        self.view_w = int(img.width * self.scale)
        self.view_h = int(img.height * self.scale)
        self.ox = (VIEW_SIZE - self.view_w) // 2
        self.oy = (VIEW_SIZE - self.view_h) // 2

        view = img.resize((self.view_w, self.view_h), Image.LANCZOS)
        self.photo = ImageTk.PhotoImage(view, master=self.root)

        self.canvas.delete("all")
        self.canvas.create_image(self.ox, self.oy, anchor="nw", image=self.photo)
        self.canvas.config(cursor="cross")

        # Default selection: largest centered square
        side = min(self.view_w, self.view_h)
        x1 = self.ox + (self.view_w - side) // 2
        y1 = self.oy + (self.view_h - side) // 2
        self.box = [x1, y1, x1 + side, y1 + side]
        self.canvas.create_rectangle(*self.box, outline="red", width=2, tags="sel")
        self.hint_label.config(text="Drag on the image to choose a square area for the icon")

    def reset_icon(self):
        """Back to the default icon (no custom image)."""
        self.src_img = None
        self.box = None
        preview = draw_default_icon().resize((VIEW_SIZE // 2, VIEW_SIZE // 2), Image.LANCZOS)
        self.photo = ImageTk.PhotoImage(preview, master=self.root)
        self.canvas.delete("all")
        self.canvas.create_image(VIEW_SIZE // 2, VIEW_SIZE // 2, image=self.photo)
        self.canvas.config(cursor="arrow")
        self.hint_label.config(text="Default icon will be used (preview below)")

    def on_press(self, e):
        if self.src_img is None:
            return
        # Keep the start point inside the image area
        self.start["x"] = min(max(e.x, self.ox), self.ox + self.view_w)
        self.start["y"] = min(max(e.y, self.oy), self.oy + self.view_h)

    def on_drag(self, e):
        if self.src_img is None:
            return
        sx, sy = self.start["x"], self.start["y"]
        dx, dy = e.x - sx, e.y - sy
        # Square side, limited so the box never leaves the image
        max_x = (self.ox + self.view_w - sx) if dx >= 0 else (sx - self.ox)
        max_y = (self.oy + self.view_h - sy) if dy >= 0 else (sy - self.oy)
        side = min(max(abs(dx), abs(dy)), max_x, max_y)
        x2 = sx + side if dx >= 0 else sx - side
        y2 = sy + side if dy >= 0 else sy - side
        self.box = [min(sx, x2), min(sy, y2), max(sx, x2), max(sy, y2)]
        self.canvas.coords("sel", *self.box)

    def get_icon_image(self):
        """
        Returns a square RGBA image of ICON_CANVAS_SIZE.
        Uses the cropped user image, or the default icon if none was chosen.
        """
        if self.src_img is None or self.box is None:
            return draw_default_icon()

        x1, y1, x2, y2 = self.box
        if x2 - x1 < 4 or y2 - y1 < 4:
            return draw_default_icon()

        # Convert canvas coordinates back to ORIGINAL image coordinates
        orig_box = (int((x1 - self.ox) / self.scale), int((y1 - self.oy) / self.scale),
                    int((x2 - self.ox) / self.scale), int((y2 - self.oy) / self.scale))
        cropped = self.src_img.crop(orig_box)
        return cropped.resize((ICON_CANVAS_SIZE, ICON_CANVAS_SIZE), Image.LANCZOS)

    # ------------------------------------------------------------------
    # Build
    # ------------------------------------------------------------------
    def start_build(self):
        script = self.script_var.get().strip()
        if not script or not os.path.isfile(script):
            messagebox.showwarning("Missing file", "Please select a valid Python file.",
                                   parent=self.root)
            return

        default_name = os.path.splitext(os.path.basename(script))[0]
        app_name = clean_file_name(self.name_var.get(), default_name)
        icon_img = self.get_icon_image()

        self.build_btn.config(state="disabled")
        self.status_var.set("Building... please wait (this can take a minute).")
        self.result = {}

        self.worker = threading.Thread(target=self.build, args=(script, app_name, icon_img),
                                       daemon=True)
        self.worker.start()
        self.root.after(300, self.poll_build)

    def build(self, script, app_name, icon_img):
        """
        Runs in a background thread. Uses PyInstaller as a library, so no
        external Python or pip is needed. Only the final 'dist' folder is kept.
        """
        try:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            base_dir = os.path.join(os.path.dirname(script), f"PKG{stamp}")
            dist_dir = os.path.join(base_dir, "dist")
            os.makedirs(dist_dir, exist_ok=True)

            # build, spec and icon files go to a temp folder that is auto-deleted
            with tempfile.TemporaryDirectory() as tmp:
                build_dir = os.path.join(tmp, "build")
                spec_dir = os.path.join(tmp, "spec")
                os.makedirs(build_dir)
                os.makedirs(spec_dir)

                icon_path = save_icon_file(icon_img, tmp)

                args = [
                    "--clean",
                    "--noconfirm",
                    "--name", app_name,
                    "--icon", icon_path,
                    "--distpath", dist_dir,
                    "--workpath", build_dir,
                    "--specpath", spec_dir,
                ]
                if IS_MAC:
                    args += ["--windowed"]                # produces app_name.app
                else:
                    args += ["--onefile", "--noconsole"]  # produces app_name.exe on Windows
                args.append(script)

                # With --noconsole, sys.stdout/sys.stderr are None and PyInstaller's
                # logging would crash, so capture the output in a buffer instead.
                log = io.StringIO()
                failed = False
                try:
                    with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
                        PyInstaller.__main__.run(args)
                except SystemExit as e:
                    failed = e.code not in (0, None)
                except Exception as e:
                    failed = True
                    log.write(f"\n{e}")

            if failed:
                self.result = {"ok": False, "msg": f"Build failed:\n{log.getvalue()[-600:]}"}
                return

            ext = ".app" if IS_MAC else ".exe" if IS_WINDOWS else ""
            out = os.path.join(dist_dir, app_name + ext)
            self.result = {"ok": True, "msg": f"Done!\nOutput: {out}"}
        except Exception as e:
            self.result = {"ok": False, "msg": f"Error: {e}"}

    def poll_build(self):
        if self.worker is not None and self.worker.is_alive():
            self.root.after(300, self.poll_build)
            return
        self.build_btn.config(state="normal")
        self.status_var.set(self.result.get("msg", "Finished."))


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()   # required when this program is frozen into an .exe
    root = Tk()
    app = BuilderApp(root)
    root.mainloop()
