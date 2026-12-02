/* =======================================================================
 *  config.js  —— 配置文件（v3.2：支持读取 settings.json 共享参数）
 * ======================================================================= */

const GOS = {
  metaUrl:    (c)    => `https://releases.grapheneos.org/${c}-stable`,
  installZip: (c,v)  => `https://releases.grapheneos.org/${c}-install-${v}.zip`,
  factoryZip: (c,v)  => `https://releases.grapheneos.org/${c}-factory-${v}.zip`,
  installSig: (c,v)  => `https://releases.grapheneos.org/${c}-install-${v}.zip.sig`,
  sigUrl:     (c,v)  => `https://releases.grapheneos.org/${c}-factory-${v}.zip.sig`,
  allowedSigner: "contact@grapheneos.org ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIIUg/m5CoP83b0rfSCzYSVA4cw4ir49io5GPoxbgxdJE",
};

const DEVICES = {
  "lynx": {
    name: "Pixel 7a",
    gosLocalZip:    "images/lynx-grapheneos-factory.zip",
    gosExpectedSha: "",
    stock: [],
    stockLocalZip:  "images/lynx-stock-factory.zip",
  },
};

const LIB = {
  cdn: [
    "https://cdn.jsdelivr.net/npm/android-fastboot@1.1.3/dist/fastboot.min.mjs",
    "https://unpkg.com/android-fastboot@1.1.3/dist/fastboot.min.mjs",
    "https://cdn.jsdelivr.net/npm/android-fastboot@1.1.3/+esm",
    "https://esm.sh/android-fastboot@1.1.3",
  ],
  local: "./vendor/fastboot.min.mjs",
  expectedSha: "",
  cache: false,
};

const FETCH_TIMEOUT_MS = 10000;

const SHARED_SETTINGS_PROMISE = (async () => {
  try {
    const r = await fetch("settings.json", { cache: "no-store" });
    if (!r.ok) return;
    const cfg = await r.json();
    if (cfg.lib) {
      if (Array.isArray(cfg.lib.cdn) && cfg.lib.cdn.length) LIB.cdn = cfg.lib.cdn;
      if (cfg.lib.local) LIB.local = cfg.lib.local;
      if (typeof cfg.lib.expectedSha === "string") LIB.expectedSha = cfg.lib.expectedSha;
      if (typeof cfg.lib.cache === "boolean") LIB.cache = cfg.lib.cache;
    }
    if (cfg.grapheneos && cfg.grapheneos.allowedSigner) {
      GOS.allowedSigner = cfg.grapheneos.allowedSigner;
    }
  } catch (_) {}
})();
