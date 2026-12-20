// Native CLI discovery and process arguments. Kept separate so non-Windows hosts can test Windows path handling.
const path = require("node:path");

function executableName(platform) {
  return platform === "win32" ? "freehand.exe" : "freehand";
}

function bundledExecutable(resourcesPath, platform, pathApi = path) {
  return pathApi.join(resourcesPath, "freehand", executableName(platform));
}

function localExecutable(checkoutRoot, platform, pathApi = path) {
  return platform === "win32"
    ? pathApi.join(checkoutRoot, ".venv", "Scripts", "freehand.exe")
    : pathApi.join(checkoutRoot, ".venv", "bin", "freehand");
}

function searchDirectories(env, home, platform, pathApi = path) {
  const directories = String(env.PATH || "").split(pathApi.delimiter).filter(Boolean);
  if (platform === "win32") {
    for (const name of ["LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)"]) {
      if (env[name]) directories.push(pathApi.join(env[name], "Programs", "Freehand"));
    }
  } else {
    directories.push(pathApi.join(home, ".local", "bin"), "/opt/homebrew/bin", "/usr/local/bin");
  }
  return directories;
}

function accessible(file, fsApi) {
  try {
    fsApi.accessSync(file, fsApi.constants.X_OK);
    return true;
  } catch {
    return false;
  }
}

function findExecutable({ platform, resourcesPath, checkoutRoot, env, home, packaged, chosen, fsApi, pathApi = path,
  allowOverrides = true }) {
  // Development overrides remain the default for existing macOS/Linux behavior. A managed caller must opt out;
  // ignoring FREEHAND_BIN and the saved picker then leaves only the bundled/native install locations.
  if (allowOverrides && env.FREEHAND_BIN) return env.FREEHAND_BIN;
  if (allowOverrides && !packaged) {
    const local = localExecutable(checkoutRoot, platform, pathApi);
    if (accessible(local, fsApi)) return local;
  }
  const bundled = bundledExecutable(resourcesPath, platform, pathApi);
  if (accessible(bundled, fsApi)) return bundled;
  if (allowOverrides && chosen && accessible(chosen, fsApi)) return chosen;
  const directories = allowOverrides ? searchDirectories(env, home, platform, pathApi) : [];
  for (const directory of directories) {
    const candidate = pathApi.join(directory, executableName(platform));
    if (accessible(candidate, fsApi)) return candidate;
  }
  return null;
}

function serviceLaunch(executable, platform) {
  if (typeof executable !== "string" || !executable || executable.includes("\0")) {
    throw new TypeError("A valid Freehand executable is required");
  }
  // spawn(exe, args) avoids cmd.exe and preserves spaces/metacharacters in Windows paths as one executable path.
  // PyInstaller's onedir exe needs no python -m or shell wrapper; arguments are identical on every OS.
  return { file: executable, args: ["web", "--background"], windowsVerbatimArguments: platform === "win32" };
}

module.exports = { accessible, bundledExecutable, executableName, findExecutable, localExecutable,
  searchDirectories, serviceLaunch };
