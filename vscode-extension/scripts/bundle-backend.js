/**
 * Copies the Python backend (agent_server.py + backend/) into the extension's
 * `server/` folder so it can be shipped inside the .vsix. Runs automatically
 * before packaging (see the "package" npm script).
 */
const fs = require("fs");
const path = require("path");

const extRoot = path.resolve(__dirname, "..");
const projectRoot = path.resolve(extRoot, ".."); // parent = Agentic_Coding
const destDir = path.join(extRoot, "server");

function copyFile(src, dst) {
  fs.mkdirSync(path.dirname(dst), { recursive: true });
  fs.copyFileSync(src, dst);
}

function copyDir(src, dst) {
  fs.mkdirSync(dst, { recursive: true });
  for (const entry of fs.readdirSync(src, { withFileTypes: true })) {
    if (entry.name === "__pycache__") continue;
    const s = path.join(src, entry.name);
    const d = path.join(dst, entry.name);
    if (entry.isDirectory()) copyDir(s, d);
    else copyFile(s, d);
  }
}

console.log("[bundle] Copying Python backend into extension...");

// Clean previous bundle
if (fs.existsSync(destDir)) {
  fs.rmSync(destDir, { recursive: true, force: true });
}
fs.mkdirSync(destDir, { recursive: true });

// 1. agent_server.py
const serverSrc = path.join(projectRoot, "agent_server.py");
if (!fs.existsSync(serverSrc)) {
  console.error("[bundle] ERROR: agent_server.py not found at " + serverSrc);
  process.exit(1);
}
copyFile(serverSrc, path.join(destDir, "agent_server.py"));

// 2. backend/ package
const backendSrc = path.join(projectRoot, "backend");
if (!fs.existsSync(backendSrc)) {
  console.error("[bundle] ERROR: backend/ folder not found at " + backendSrc);
  process.exit(1);
}
copyDir(backendSrc, path.join(destDir, "backend"));

// 3. requirements for the server. Core = anthropic; VBA/Excel support is
//    optional (features degrade gracefully) but needed for read_vba /
//    import_vba_module / run_excel_macro to actually run on a teammate's box.
fs.writeFileSync(
  path.join(destDir, "requirements.txt"),
  [
    "anthropic>=0.40.0",
    "oletools>=0.60                            # read_vba: extract macros from .xlsm/.xlsb/.docm",
    'pywin32>=306 ; sys_platform == "win32"    # import_vba_module / run_excel_macro via Excel COM',
    "",
  ].join("\n")
);

console.log("[bundle] Done. Bundled backend into " + destDir);
