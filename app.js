/* =======================================================================
 *  app.js —— 主程序（v3.3：干跑预检 + 保留数据升级 + Root助手 + 历史快照 + 多设备隔离）
 * ======================================================================= */

let FastbootDevice, setDebugLevel, configureZip;
let device = null, detected = null, flashBlob = null, flashSha = null, flashVer = null;
let prepareSeq = 0;
let verifiedDevicesMap = {};  // serial -> {serial, codename, system, sysKey, android}

const $ = (id)=>document.getElementById(id);
const logEl = $("log");

function esc(s){
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"
  }[c]));
}

function log(m){
  const t = new Date().toLocaleTimeString();
  logEl.textContent += `[${t}] ${m}\n`;
  logEl.scrollTop = logEl.scrollHeight;
}

function selectedSerial(){
  const sel = $("cliSerialSelect");
  return sel ? (sel.value || "") : "";
}

function selectedZipFile(){
  const sel = $("cliZipSelect");
  return sel ? (sel.value || "") : "";
}

function isKeepDataChecked(){
  const cb = $("keepDataChk");
  return !!(cb && cb.checked && !cb.disabled);
}

/* ---------- 保留数据模式（Dirty Flash）防呆联动 ---------- */
function updateDirtyFlashGuard(){
  const cb = $("keepDataChk");
  const hint = $("keepDataHint");
  if(!cb) return;
  const targetOs = (document.querySelector('input[name="os"]:checked') || {}).value || "stock";

  const curSerial = selectedSerial();
  const vInfo = curSerial ? verifiedDevicesMap[curSerial] : Object.values(verifiedDevicesMap)[0];
  const verifiedSysKey = vInfo ? vInfo.sysKey : null;
  if(verifiedSysKey && verifiedSysKey !== "unknown" && verifiedSysKey !== targetOs){
    cb.checked = false;
    cb.disabled = true;
    if(hint){
      hint.innerHTML = `<span class="warn">⛔ 检测到当前手机系统与目标系统不同（跨系统切换），已强制锁定为「清空全部数据」以防变砖。</span>`;
    }
  } else {
    cb.disabled = false;
    if(hint){
      hint.innerHTML = cb.checked
        ? `<span class="warn">⚠️ 已开启保留数据模式（跳过擦除 userdata）：仅限同系统版本升级！若开机卡死请取消勾选后完整重刷。</span>`
        : `默认清空全部数据（最安全，跨系统刷机必选）；仅同系统版本升级时可勾选此项保留用户数据。`;
    }
  }
}

/* ---------- 环境与后端服务自检 + 心跳 ---------- */
async function checkEnv(){
  const b = $("envBanner"), secure = window.isSecureContext, hasUSB = "usb" in navigator;
  if(!hasUSB || !secure){
    const r = [];
    if(!hasUSB) r.push("当前浏览器不支持 WebUSB（请用 Chrome 或 Edge）");
    if(!secure) r.push("不是安全环境：WebUSB 只在 https:// 或 http://localhost 下可用——请用 http://localhost:8000 访问，不要用局域网 IP");
    b.className = "banner bad";
    b.innerHTML = "⛔ 无法使用 WebUSB：<br>• " + r.map(esc).join("<br>• ");
    b.classList.remove("hidden");
    $("connectBtn").disabled = true;
  } else {
    b.className = "banner ok";
    b.textContent = "✅ 浏览器 WebUSB 环境正常。";
    b.classList.remove("hidden");
  }

  try{
    const r = await fetch("/api/ping", {cache:"no-store"});
    if(r.ok){
      const j = await r.json();
      if(j.ok){
        b.innerHTML += "<br>✅ 本地命令行后端服务（<code>server.py</code>）已连接，可使用命令行刷机、干跑预检、Root修补与历史回滚。";
        if(j.verifiedDevices && typeof j.verifiedDevices === "object"){
          verifiedDevicesMap = j.verifiedDevices;
          updateDirtyFlashGuard();
        }
        // 维持轻量心跳（配合 --auto-exit 参数使用）
        setInterval(()=>{ fetch("/api/heartbeat", {method:"POST"}).catch(()=>{}); }, 15000);
      }
    }
  }catch(_){
    b.className = "banner bad";
    b.innerHTML += "<br>⚠️ 未检测到本地 Python 后端服务（<code>server.py</code>）。如需使用「命令行刷机 / 验证系统 / 命令行上锁」，请先运行 <code>serve.bat</code> 并通过 <code>http://localhost:8000</code> 打开本页。";
  }
}

function fetchT(url, ms, opt={}){
  const c = new AbortController();
  const t = setTimeout(()=>c.abort(), ms);
  return fetch(url, {...opt, signal:c.signal}).finally(()=>clearTimeout(t));
}

async function sha256(blob){
  const buf = await blob.arrayBuffer();
  const h = await crypto.subtle.digest("SHA-256", buf);
  return [...new Uint8Array(h)].map(b=>b.toString(16).padStart(2, "0")).join("");
}

/* ---------- 加载 fastboot.js ---------- */
async function loadLib(){
  if(FastbootDevice) return true;
  if(typeof SHARED_SETTINGS_PROMISE !== "undefined") await SHARED_SETTINGS_PROMISE;
  const CACHE = "pixel-flasher-lib";
  const man = await loadManifest();
  const expected = (LIB.expectedSha || "").trim() || ((man.lib && man.lib.sha256) || "");

  const importText = async (text, label) => {
    const blob = new Blob([text], {type:"text/javascript"});
    const sha = await sha256(blob);
    log(`刷机库 SHA-256（${label}）：${sha}`);
    if(expected){
      if(sha.toLowerCase() !== expected.toLowerCase()){
        const err = new Error("库 SHA-256 与预期不符，拒绝执行（可能被篡改）");
        err.tampered = true;
        throw err;
      }
      log("✅ 库 SHA-256 校验通过。");
    }else{
      log("⚠️ 未配置库预期 SHA-256。请核对上面的值后填进 settings.json 的 lib.expectedSha。");
    }
    const url = URL.createObjectURL(blob);
    try{
      const mod = await import(/* @vite-ignore */ url);
      FastbootDevice = mod.FastbootDevice;
      setDebugLevel = mod.setDebugLevel;
      configureZip = mod.configureZip;
      if(!FastbootDevice) throw new Error("库已加载但未导出 FastbootDevice（文件可能不对）");
      if(configureZip){ try{ configureZip({useWebWorkers:false}); }catch(_){} }
      if(setDebugLevel) setDebugLevel(1);
      log(`✅ 刷机库已加载（${label}）`);
      return text;
    } finally {
      URL.revokeObjectURL(url);
    }
  };

  try{
    log(`优先加载本地库：${LIB.local}`);
    const r = await fetch(LIB.local, {cache:"no-store"});
    if(!r.ok) throw new Error("HTTP " + r.status);
    await importText(await r.text(), "本地 vendor/");
    return true;
  }catch(e){
    if(e && e.tampered){ libFail("本地库校验失败"); return false; }
    log(`本地无库或不可用（${e.message}），试 CDN…`);
  }

  if(LIB.cache && "caches" in window){
    try{
      const c = await caches.open(CACHE);
      const r = await c.match("lib");
      if(r){ await importText(await r.text(), "浏览器缓存"); return true; }
    }catch(_){}
  }

  for(const url of LIB.cdn){
    try{
      log(`从 CDN 下载刷机库：${url}`);
      const r = await fetchT(url, FETCH_TIMEOUT_MS);
      if(!r.ok) throw new Error("HTTP " + r.status);
      const text = await importText(await r.text(), "CDN");
      if(LIB.cache && "caches" in window){
        try{
          const c = await caches.open(CACHE);
          await c.put("lib", new Response(text));
          log("已缓存库到浏览器。");
        }catch(_){}
      }
      return true;
    }catch(e){
      log(`CDN 失败（${e.message}）`);
      if(e && e.tampered){ libFail("CDN 库校验失败"); return false; }
    }
  }
  libFail("自动下载失败");
  return false;
}

function libFail(reason){
  const url = "https://cdn.jsdelivr.net/npm/android-fastboot@1.1.3/dist/fastboot.min.mjs";
  log(`❌ 刷机库加载失败（${reason}）。需要手动下载 fastboot.min.mjs 放进 vendor/。`);
  let hb = document.getElementById("libFailBanner");
  if(!hb){
    hb = document.createElement("section");
    hb.id = "libFailBanner";
    hb.className = "banner bad";
    $("envBanner").insertAdjacentElement("afterend", hb);
  }
  hb.innerHTML = `❌ 刷机库没加载成功（${esc(reason)}）。<br>请把 <code>fastboot.min.mjs</code> 下载后放进 <code>vendor/</code> 目录，再刷新本页。<br>正在为你打开下载页… 若未自动打开，<a href="${esc(url)}" target="_blank" rel="noopener">点这里下载</a>。`;
  try{ window.open(url, "_blank"); }catch(_){}
}

/* ---------- 连接设备 + 识别机型 ---------- */
async function applyDetectedProduct(product, sourceLabel){
  const man = await loadManifest();
  const nameFromManifest = (man.names && man.names[product]) || "";
  const info = $("deviceInfo");
  const cfg = DEVICES[product];
  detected = {codename:product, name:(cfg ? cfg.name : (nameFromManifest || product)), ...(cfg || {})};
  if(cfg){
    info.className = "device-info ok";
    info.innerHTML = `✅ 已识别（${esc(sourceLabel)}）：<b>${esc(detected.name)}</b>（代号 <code>${esc(product)}</code>）`;
  } else if(nameFromManifest){
    info.className = "device-info ok";
    info.innerHTML = `✅ 已识别（${esc(sourceLabel)}）：<b>${esc(nameFromManifest)}</b>（代号 <code>${esc(product)}</code>，来自本地机型字典）`;
  } else {
    info.className = "device-info bad";
    info.innerHTML = `⚠️ 代号 <code>${esc(product)}</code> 暂无名称映射。仍可自动获取 GrapheneOS；原厂需放入 <code>images/</code> 或在 <code>config.js</code> 补 stock。`;
  }
  info.classList.remove("hidden");
  if(window.checkAndOfferSubscribeDevice){
    window.checkAndOfferSubscribeDevice(product, cfg ? cfg.name : nameFromManifest);
  }
  buildStockSelect();
  await prepareImage();
}

$("connectBtn").addEventListener("click", async ()=>{
  if(!await loadLib()) return;
  try{
    log("请求 USB 授权…（浏览器弹框里选你的 Pixel）");
    device = new FastbootDevice();
    await device.connect();
    const product = await device.getVariable("product");
    log(`设备已连接，代号：${product}`);
    await refreshUnlockState();
    $("unlockBtn").disabled = false;
    await applyDetectedProduct(product, "WebUSB");
  }catch(e){
    device = null;
    const info = $("deviceInfo");
    info.className = "device-info bad";
    info.innerHTML = "连接失败。请确认手机已进 Fastboot 模式、数据线能传数据。<br>若弹框里根本没设备，展开下方「连不上怎么办」排查（常是 Windows 驱动或线的问题）。<br><small>" + esc(e.message) + "</small>";
    info.classList.remove("hidden");
    const t = document.getElementById("connTrouble");
    if(t) t.open = true;
    log("❌ 连接失败：" + e.message);
  }
});

function buildStockSelect(){
  const sel = $("stockVer");
  sel.innerHTML = "";
  const list = (detected && detected.stock) || [];
  list.forEach((s, i)=>{
    const o = document.createElement("option");
    o.value = i;
    o.textContent = s.ver || `版本${i+1}`;
    sel.appendChild(o);
  });
  if(!list.length){
    const o = document.createElement("option");
    o.value = "-1";
    o.textContent = "（优先读 images/ 本地最新包，或使用下方命令行刷机）";
    sel.appendChild(o);
  }
}

function enableFlashBtnUnlessGos(){
  const checked = document.querySelector('input[name="os"]:checked');
  const isGos = checked && checked.value === "grapheneos";
  const fb = $("flashBtn");
  if(!fb) return;
  if(isGos){
    fb.disabled = true;
    fb.textContent = "⚡ GrapheneOS 请用下方命令行刷机（WebUSB 不支持）";
  } else {
    fb.textContent = "⚡ 开始刷入（WebUSB）";
    fb.disabled = !(device && flashBlob);
  }
}

function refreshOsUI(){
  const checked = document.querySelector('input[name="os"]:checked');
  const isStock = checked && checked.value === "stock";
  const isGos = checked && checked.value === "grapheneos";
  const sp = $("stockPickWrap"); if(sp) sp.classList.toggle("hidden", !isStock);
  const sw = document.getElementById("stockWarn"); if(sw) sw.classList.toggle("hidden", !isStock);
  const cw = document.getElementById("cliStockWrap"); if(cw) cw.classList.remove("hidden");
  const gw = document.getElementById("gosOfficialTip"); if(gw) gw.classList.toggle("hidden", !isGos);
  enableFlashBtnUnlessGos();
  updateDirtyFlashGuard();
}

document.querySelectorAll('input[name="os"]').forEach(r=>r.addEventListener("change", ()=>{
  refreshOsUI();
  if(detected) prepareImage();
  if(window.runPreflight) window.runPreflight(false);
}));
refreshOsUI();

const keepDataEl = $("keepDataChk");
if(keepDataEl) keepDataEl.addEventListener("change", updateDirtyFlashGuard);

$("stockVer").addEventListener("change", ()=>{ if(detected) prepareImage(); });
$("manualFile").addEventListener("change", async (e)=>{
  const f = e.target.files[0];
  if(!f) return;
  flashBlob = f;
  log(`已手动选择文件：${f.name}（${(f.size/1e9).toFixed(2)} GB）`);
  await finalizeImage("", "手动选择", null, false, ++prepareSeq);
});

async function gosLatestVersion(c){
  const r = await fetchT(GOS.metaUrl(c), FETCH_TIMEOUT_MS);
  if(!r.ok) throw new Error("metadata HTTP " + r.status);
  const v = (await r.text()).trim().split(/\s+/)[0];
  if(!v) throw new Error("metadata 为空");
  return v;
}

let MANIFEST = null;
async function loadManifest(){
  if(MANIFEST !== null) return MANIFEST;
  try{
    const r = await fetch("images/manifest.json", {cache:"no-store"});
    MANIFEST = r.ok ? await r.json() : {};
    if(r.ok) log("已读取本地镜像清单 manifest.json（更新于 " + (MANIFEST.updated || "?") + "）");
  }catch(_){
    MANIFEST = {};
  }
  try{
    const h = await fetch("health.txt", {cache:"no-store"});
    if(h.ok){
      const t = await h.text();
      if(t.includes("异常")){
        let hb = document.getElementById("healthBanner");
        if(!hb){
          hb = document.createElement("section");
          hb.id = "healthBanner";
          hb.className = "banner bad";
          $("envBanner").insertAdjacentElement("afterend", hb);
        }
        hb.innerHTML = "⚠️ 本地镜像更新脚本上次报告了异常（如原厂解析失效）。本地镜像可能不是最新，请查看项目目录下的 health.txt。";
        log("⚠️ health.txt 报告异常，详见顶部提示。");
      }
    }
  }catch(_){}
  return MANIFEST;
}

async function prepareImage(){
  const seq = ++prepareSeq;
  flashBlob = null; flashSha = null; flashVer = null;
  $("flashBtn").disabled = true;
  $("manualWrap").classList.add("hidden");
  $("verifyCard").style.display = "none";

  const os = document.querySelector('input[name="os"]:checked').value;
  const st = $("imageStatus");
  const code = detected.codename;
  $("stockPickWrap").classList.toggle("hidden", os !== "stock");
  const man = await loadManifest();
  if(seq !== prepareSeq) return;

  if(os === "grapheneos"){
    const gw = document.getElementById("gosOfficialTip");
    if(gw) gw.classList.remove("hidden");

    const g = man.graphene && man.graphene[code];
    if(g && g.file){
      st.textContent = `正在载入本地 GrapheneOS 镜像（${g.version || ""}）…`;
      if(await loadLocal(g.file, seq)){
        await finalizeImage(g.sha256 || detected.gosExpectedSha || "", "GrapheneOS（本地最新）", null, true, seq);
        return;
      }
    }
    if(seq !== prepareSeq) return;

    let ver = null;
    try{
      let urls;
      if(detected.gosOverrideUrl){
        urls = [detected.gosOverrideUrl];
      } else {
        st.textContent = "本地无镜像，正在查询 GrapheneOS 最新版本…";
        ver = await gosLatestVersion(code);
        if(seq !== prepareSeq) return;
        urls = [GOS.installZip(code, ver), GOS.factoryZip(code, ver)];
        log(`GrapheneOS 最新版本：${ver}`);
      }
      let r = null, used = null;
      for(const u of urls){
        st.textContent = "正在从官网下载 GrapheneOS 镜像…";
        log("尝试下载：" + u);
        try{
          const rr = await fetchT(u, FETCH_TIMEOUT_MS);
          if(seq !== prepareSeq) return;
          if(rr.ok){ r = rr; used = u; break; }
          log("该命名不可用 HTTP " + rr.status + "，换下一种…");
        }catch(err){
          if(seq !== prepareSeq) return;
          log("该命名请求失败（" + err.message + "），换下一种…");
        }
      }
      if(!r) throw new Error("install/factory 两种命名都拿不到");
      flashBlob = await r.blob();
      if(seq !== prepareSeq) return;
      log("官网 GrapheneOS 下载完成：" + used);
      await finalizeImage(
        detected.gosExpectedSha || "",
        "GrapheneOS",
        ver ? {codename:code, ver, isInstall: used.includes("-install-")} : null,
        false,
        seq
      );
    }catch(e){
      if(seq !== prepareSeq) return;
      log(`官网 GrapheneOS 失败（${e.message}），回退本地备用…`);
      if(await loadLocal(detected.gosLocalZip, seq)){
        await finalizeImage(detected.gosExpectedSha || "", "GrapheneOS", null, false, seq);
      } else if(seq === prepareSeq){
        showManual(st, "GrapheneOS");
      }
    }
  } else {
    const s = man.stock && man.stock[code];
    if(s && s.file){
      st.textContent = `正在载入本地原厂镜像（${s.ver || ""}）…`;
      if(await loadLocal(s.file, seq)){
        await finalizeImage(s.sha256 || "", "原厂（本地最新）", null, true, seq);
        return;
      }
    }
    if(seq !== prepareSeq) return;

    const list = detected.stock || [];
    const idx = parseInt($("stockVer").value, 10);
    const item = (idx >= 0) ? list[idx] : null;
    if(item && item.url){
      try{
        st.textContent = `正在从官网下载原厂镜像（${item.ver}）…`;
        log("下载：" + item.url);
        const r = await fetchT(item.url, FETCH_TIMEOUT_MS);
        if(seq !== prepareSeq) return;
        if(!r.ok) throw new Error("HTTP " + r.status);
        flashBlob = await r.blob();
        if(seq !== prepareSeq) return;
        log("官网原厂下载完成。");
        await finalizeImage(item.sha256 || "", "原厂", null, false, seq);
      }catch(e){
        if(seq !== prepareSeq) return;
        log(`官网原厂失败（${e.message}），回退本地…`);
        if(await loadLocal(detected.stockLocalZip, seq)){
          await finalizeImage("", "原厂", null, false, seq);
        } else if(seq === prepareSeq){
          showManual(st, "原厂");
        }
      }
    } else {
      if(await loadLocal(detected.stockLocalZip, seq)){
        await finalizeImage("", "原厂", null, false, seq);
      } else if(seq === prepareSeq){
        showManual(st, "原厂");
      }
    }
  }
}

async function loadLocal(path, seq){
  if(!path) return false;
  try{
    const r = await fetch(path);
    if(seq !== undefined && seq !== prepareSeq) return false;
    if(!r.ok) throw new Error("HTTP " + r.status);
    flashBlob = await r.blob();
    if(seq !== undefined && seq !== prepareSeq) return false;
    log("本地镜像载入成功：" + path);
    return true;
  }catch(e){
    log("本地镜像不可用：" + e.message);
    return false;
  }
}

function showManual(st, label){
  st.innerHTML = `❌ 官网与本地清单都没有 ${esc(label)} 镜像。若已把镜像放进 <code>images/</code>，可直接用下方「命令行刷机」；或手动选本地文件：`;
  $("manualWrap").classList.remove("hidden");
  $("flashBtn").disabled = true;
}

async function finalizeImage(expected, label, gosInfo, trusted, seq){
  if(seq !== undefined && seq !== prepareSeq) return;
  const st = $("imageStatus");
  const gb = (flashBlob.size / 1e9).toFixed(2);
  if(trusted && expected){
    flashSha = expected;
    st.innerHTML = `✅ ${esc(label)} 就绪（${gb} GB）<br><small>已由更新脚本校验（SHA-256 一致），跳过重复计算</small>`;
    log("✅ 本地镜像已由脚本校验，跳过网页端 SHA 重算（省内存）。");
    if(gosInfo) showVerifyCmd(gosInfo);
    enableFlashBtnUnlessGos();
    return;
  }

  st.textContent = "正在计算镜像 SHA-256…（大文件可能占用较多内存，请稍候）";
  let digest = "";
  try{
    digest = await sha256(flashBlob);
  }catch(e){
    if(seq !== undefined && seq !== prepareSeq) return;
    log(`⚠️ 浏览器无法一次性计算 ${gb} GB 大文件 SHA-256（${e.message}），请改用下方「命令行刷机」。`);
    st.innerHTML = `⚠️ ${esc(label)}（${gb} GB）超出浏览器单次内存缓冲上限，无法在网页端计算 SHA-256。<br><small>请把该镜像放入 <code>images/</code> 目录，改用下方「🖥️ 命令行刷机」（Python 后端流式校验并刷写）。</small>`;
    if(gosInfo) showVerifyCmd(gosInfo);
    enableFlashBtnUnlessGos();
    return;
  }
  if(seq !== undefined && seq !== prepareSeq) return;
  flashSha = digest;
  log("镜像 SHA-256: " + flashSha);
  if(expected){
    if(expected.toLowerCase() === flashSha.toLowerCase()){
      st.innerHTML = `✅ ${esc(label)} 校验通过（${gb} GB）<br><small>SHA-256 与预期一致</small>`;
      log("✅ SHA-256 校验通过。");
    } else {
      st.innerHTML = `⛔ <b>${esc(label)} 校验失败！可能损坏或被篡改，已禁止刷入。</b><br><small>实际 ${esc(flashSha)}<br>预期 ${esc(expected)}</small>`;
      log("⛔ SHA-256 不符，已阻止刷入。");
      $("flashBtn").disabled = true;
      return;
    }
  } else {
    st.innerHTML = `✅ ${esc(label)} 就绪（${gb} GB）<br><small>SHA-256: <code>${esc(flashSha)}</code><br>⚠️ 未配置预期值，请自行与官网公布的 SHA-256 核对后再刷</small>`;
    log("⚠️ 未配置预期 SHA-256，仅显示实际值供人工核对。");
  }
  if(gosInfo) showVerifyCmd(gosInfo);
  enableFlashBtnUnlessGos();
}

function showVerifyCmd(gosInfo){
  const {codename, ver, isInstall} = gosInfo;
  const zipUrl = isInstall ? GOS.installZip(codename, ver) : GOS.factoryZip(codename, ver);
  const sigUrl = isInstall ? GOS.installSig(codename, ver) : GOS.sigUrl(codename, ver);
  const zipName = `${codename}-${isInstall ? "install" : "factory"}-${ver}.zip`;
  const cmd =
`# 1) 下载镜像与签名
curl -O ${zipUrl}
curl -O ${sigUrl}
# 2) 准备 allowed_signers（只需一次）
echo '${GOS.allowedSigner}' > allowed_signers
# 3) 验证签名（出现 Good signature 即为官方正版）
ssh-keygen -Y verify -f allowed_signers -I contact@grapheneos.org -n factory_images \\
  -s ${zipName}.sig < ${zipName}`;
  $("verifyCmd").textContent = cmd;
  $("verifyCard").style.display = "";
}

$("copyCmd").addEventListener("click", ()=>{
  navigator.clipboard.writeText($("verifyCmd").textContent).then(()=>log("验签命令已复制。"));
});

/* ---------- 解锁 / 刷入 / 上锁 ---------- */
async function refreshUnlockState(){
  const el = $("unlockState");
  try{
    const u = await device.getVariable("unlocked");
    if(u === "yes"){
      el.innerHTML = "✅ Bootloader 已解锁，可直接进行第 4 步刷入（本步可跳过）。";
      log("ℹ Bootloader 已解锁。");
      return "yes";
    }
    if(u === "no"){
      el.innerHTML = "⚠️ Bootloader 未解锁（unlocked=no）。请先按下面①开好 OEM 解锁，再点解锁按钮。";
      log("⚠️ Bootloader 未解锁。");
      return "no";
    }
    el.innerHTML = "ℹ 无法读取解锁状态（该机型可能不报告），可直接尝试解锁。";
    return "?";
  }catch(_){
    el.innerHTML = "ℹ 无法读取解锁状态，可直接尝试解锁。";
    return "?";
  }
}

$("unlockBtn").addEventListener("click", async ()=>{
  if(!device){ log("请先点击「连接 Pixel」。"); return; }
  if(!confirm("解锁会清空手机全部数据，确定继续吗？\n点确定后【看手机屏幕】：用音量键选 Unlock the bootloader，电源键确认。")) return;
  try{
    log("发送 flashing unlock…请立刻看手机屏幕并用音量/电源键确认。");
    $("unlockState").innerHTML = "⏳ 已发送解锁命令，请在手机屏幕上确认（音量键选 Unlock、电源键确定）…";
    await device.runCommand("flashing unlock");
    log("命令已发送。正在等待手机确认并检测解锁结果…");
    let ok = false;
    for(let i = 0; i < 30; i++){
      await new Promise(r=>setTimeout(r, 2000));
      try{
        if(!device.isConnected){ await device.connect(); }
        const u = await device.getVariable("unlocked");
        if(u === "yes"){ ok = true; break; }
      }catch(_){}
    }
    if(ok){
      $("unlockState").innerHTML = "✅ 解锁成功！可以进行第 4 步刷入了。";
      log("✅ 检测到已解锁。");
    } else {
      $("unlockState").innerHTML = "ℹ 解锁命令已发送。确认后设备会<b>自动清空并重启</b>、通常会退出 Fastboot（属正常，不是失败）。<br>请让手机<b>重新进入 Fastboot 模式</b>→点「连接 Pixel」重连，状态应显示已解锁，然后进行第 4 步。";
      log("ℹ 设备确认解锁后会重启退出 Fastboot（正常）。请重新进 Fastboot 并重连。");
    }
  }catch(e){
    log("解锁返回：" + e.message);
    $("unlockState").innerHTML = "解锁命令返回：" + esc(e.message);
  }
});

$("flashBtn").addEventListener("click", async ()=>{
  if(!device){ log("未连接设备，请先点「连接 Pixel」。"); return; }
  if(!flashBlob){ log("无可刷镜像。"); return; }
  const os = document.querySelector('input[name="os"]:checked').value;
  const label = os === "grapheneos" ? "GrapheneOS" : "原厂 Android";
  const devName = (detected && detected.name) ? detected.name : "当前设备";
  const wipe = !isKeepDataChecked();
  let warnExtra = (os === "stock") ? "\n\n⚠️ 原厂镜像兼容性有风险：刷完先重启验证能开机，确认前【不要上锁】。\n回原厂+上锁更推荐用下方「命令行刷机」。" : "";
  if(!confirm(`即将把 ${label} 刷入 ${devName}（${wipe ? "清空数据" : "保留用户数据 Dirty Flash"}）。\nSHA-256: ${flashSha || "未计算"}\n刷写中勿拔线。${warnExtra}\n\n确定？`)) return;

  const wrap = $("progressWrap"), fill = $("progressFill"), pt = $("progressText");
  wrap.classList.remove("hidden");
  $("flashBtn").disabled = true;
  try{
    log(`开始刷入 ${label}（${wipe ? "清空数据" : "保留数据"}）…`);
    if(os === "stock" && window.FlashEngine){
      log("使用手动刷写引擎（逐分区 + 确认模式切换）。");
      await window.FlashEngine.flashFactoryManual(device, flashBlob, wipe, {
        log: log,
        setStatus: (s)=>{ pt.textContent = s; },
        onProgress: (partition, p)=>{
          const pct = Math.round((p || 0) * 100);
          fill.style.width = pct + "%";
          pt.textContent = `${partition} … ${pct}%`;
        },
        manualConnect: async ()=>{ try{ await device.connect(); }catch(_){} },
      });
    } else {
      await device.flashFactoryZip(flashBlob, wipe,
        ()=>{
          pt.textContent = "设备正在重启切换模式（可能短暂黑屏），等待自动重连…";
          log("⚙ 设备重启切换模式，等待自动重连（勿拔线）…");
        },
        (action, item, progress)=>{
          const pct = Math.round((progress || 0) * 100);
          fill.style.width = pct + "%";
          pt.textContent = `${action} ${item} … ${pct}%`;
          if(progress === 0) log(`→ ${action} ${item}`);
        }
      );
    }
    fill.style.width = "100%";
    pt.textContent = "刷入完成 ✅";
    log(`✅ ${label} 刷入完成！`);
    log("⚠️ 【重要·防变砖】现在请先让手机【重启进入系统】，确认能正常开机、能用。");
    const le = document.getElementById("unlockState");
    if(le){
      le.innerHTML = "✅ 刷入完成。<b>请先重启手机确认能正常进系统</b>，确认无误后再考虑第 5 步上锁（未验证就上锁易变砖）。";
    }
  }catch(e){
    log("❌ 刷入失败：" + e.message);
    pt.textContent = "刷入失败：" + e.message;
  }finally{
    enableFlashBtnUnlessGos();
  }
});

$("lockBtn").addEventListener("click", async ()=>{
  if(!device){ log("未连接 WebUSB 设备，请先在 Fastboot 模式下点「连接 Pixel」。"); return; }
  if(!confirm("【防变砖确认 1/2】你是否已经让手机重启、并确认能正常进入系统？\n如果还没验证开机，请点取消，先重启验证！")) return;
  if(!confirm("【防变砖确认 2/2】上锁会再次清空数据。\n确认：刚才刷入已完整成功、系统能正常开机。\n（回原厂上锁必须是完整官方镜像，否则变砖）\n确定上锁？")) return;
  try{
    log("发送 flashing lock…请在手机确认。");
    await device.runCommand("flashing lock");
    log("已发送。");
  }catch(e){
    log("上锁返回：" + e.message);
  }
});

/* ========== 干跑预检清单（Pre-flight Report）========== */
window.runPreflight = async function(verifySha){
  const box = $("preflightList");
  if(!box) return;
  box.innerHTML = "<div style='color:var(--muted);font-size:13px'>⏳ 正在执行刷机前干跑预检…</div>";
  const osVal = (document.querySelector('input[name="os"]:checked') || {}).value || "stock";
  try{
    const r = await fetch("/api/preflight", {
      method: "POST",
      headers: {"Content-Type":"application/json"},
      body: JSON.stringify({
        os: osVal,
        zipFile: selectedZipFile(),
        serial: selectedSerial(),
        verifySha: !!verifySha,
      })
    });
    const j = await r.json();
    if(!j.ok){
      box.innerHTML = `<div style='color:var(--danger);font-size:13px'>❌ 预检异常：${esc(j.error || "未知错误")}</div>`;
      return;
    }
    const items = (j.checks || []).map(c =>
      `<div class="pf-item ${c.ok ? "ok" : "bad"}">
        <span class="pf-icon">${c.ok ? "✅" : "❌"}</span>
        <div><b>${esc(c.label)}</b>：<span class="pf-detail">${esc(c.detail)}</span></div>
      </div>`
    ).join("");
    box.innerHTML = items;

    // 同步多设备下拉框
    const probe = j.probe || {};
    const sSel = $("cliSerialSelect");
    if(sSel && Array.isArray(probe.devices)){
      const prev = sSel.value;
      sSel.innerHTML = '<option value="">自动（单台设备直连）</option>';
      probe.devices.forEach(d=>{
        const o = document.createElement("option");
        o.value = d.serial;
        o.textContent = `${d.serial}（${d.product} / slot:${d.slot} / unlocked:${d.unlocked}）`;
        sSel.appendChild(o);
      });
      if(prev && probe.devices.some(d=>d.serial === prev)) sSel.value = prev;
      else if(probe.devices.length === 1) sSel.value = probe.devices[0].serial;
    }
  }catch(e){
    box.innerHTML = `<div style='color:var(--muted);font-size:13px'>ℹ️ 后端服务未启动，暂无法执行命令行干跑预检（${esc(e.message)}）。</div>`;
  }
};

/* ========== 命令行刷机 + 探测 + 历史记录 ========== */
(function(){
  const relBtn = document.getElementById("releaseUsbBtn");
  const probeBtn = document.getElementById("cliProbeBtn");
  const pfBtn = document.getElementById("preflightBtn");
  const cliBtn = document.getElementById("cliFlashBtn");
  const zipSel = document.getElementById("cliZipSelect");
  const serSel = document.getElementById("cliSerialSelect");
  const wrap = document.getElementById("cliProgressWrap");
  const fill = document.getElementById("cliProgressFill");
  const ptxt = document.getElementById("cliProgressText");
  if(!cliBtn) return;

  async function loadLocalZips(){
    if(!zipSel) return;
    try{
      const r = await fetch("/api/local-zips", {cache:"no-store"});
      if(!r.ok) return;
      const j = await r.json();
      const prev = zipSel.value;
      zipSel.innerHTML = '<option value="">自动匹配（按当前所选系统与连接机型）</option>';
      (j.zips || []).forEach(z=>{
        const o = document.createElement("option");
        o.value = z.name;
        o.textContent = `${z.name}（${(z.size/1e9).toFixed(2)} GB）`;
        zipSel.appendChild(o);
      });
      if(prev) zipSel.value = prev;
    }catch(_){}
  }
  loadLocalZips();

  if(zipSel) zipSel.addEventListener("change", ()=>window.runPreflight(false));
  if(serSel) serSel.addEventListener("change", ()=>window.runPreflight(false));
  if(pfBtn) pfBtn.addEventListener("click", ()=>window.runPreflight(true));

  if(relBtn) relBtn.addEventListener("click", async ()=>{
    try{
      if(device){
        try{ if(device.device){ await device.device.close(); } }catch(_){}
        try{ if(device.device){ await device.device.forget(); } }catch(_){}
      }
      device = null;
      enableFlashBtnUnlessGos();
      log("🔌 已释放 WebUSB 设备占用。正在刷新命令行预检…");
      await window.runPreflight(false);
    }catch(e){
      log("释放设备异常：" + e.message);
    }
  });

  if(probeBtn) probeBtn.addEventListener("click", async ()=>{
    probeBtn.disabled = true;
    try{
      const q = selectedSerial() ? ("?serial=" + encodeURIComponent(selectedSerial())) : "";
      const r = await fetch("/api/fastboot-probe" + q, {cache:"no-store"});
      const j = await r.json();
      if(j.ok && j.connected){
        log(`🔎 命令行探测到 ${(j.devices||[]).length} 台设备，当前目标：serial=${j.serial}, product=${j.product}, unlocked=${j.unlocked}, slot=${j.slot}, mode=${j.mode}`);
        await applyDetectedProduct(j.product, "命令行 fastboot");
        const el = $("unlockState");
        if(el && j.unlocked === "yes"){
          el.innerHTML = "✅ Bootloader 已解锁（命令行探测 unlocked=yes），可直接刷入。";
        } else if(el && j.unlocked === "no"){
          el.innerHTML = "⚠️ Bootloader 未解锁（unlocked=no），请先解锁。";
        }
      } else {
        log("⚠️ 命令行未探测到设备：" + (j.reason || j.error || "未知原因"));
      }
      await window.runPreflight(false);
    }catch(e){
      log("❌ 调用命令行探测失败：" + e.message);
    }finally{
      probeBtn.disabled = false;
    }
  });

  let polling = false;
  async function poll(){
    try{
      const r = await fetch("/api/flash-progress", {cache:"no-store"});
      const s = await r.json();
      if(s.lines && s.lines.length){
        if(!poll._n) poll._n = 0;
        for(let i = poll._n; i < s.lines.length; i++){
          log("〔刷机〕" + s.lines[i]);
        }
        poll._n = s.lines.length;
      }
      const pct = Math.round((s.progress || 0) * 100);
      fill.style.width = pct + "%";
      ptxt.textContent = (s.stage ? ("[" + s.stage + "] ") : "") + pct + "%";
      if(s.done){
        polling = false;
        if(s.ok){
          ptxt.textContent = "✅ 命令行刷机完成！请在手机上重启验证。";
          log("✅ 命令行刷机完成。");
        } else {
          ptxt.textContent = "❌ 失败：" + (s.error || "见日志");
          log("❌ 命令行刷机失败：" + (s.error || ""));
        }
        cliBtn.disabled = false;
        if(window.renderHistory) window.renderHistory();
        return;
      }
    }catch(e){
      log("轮询进度失败：" + e.message);
    }
    if(polling) setTimeout(poll, 1000);
  }

  cliBtn.addEventListener("click", async ()=>{
    const osVal = (document.querySelector('input[name="os"]:checked') || {}).value || "stock";
    const osLabel = osVal === "grapheneos" ? "GrapheneOS" : "原厂 Android";
    const chosenZip = selectedZipFile();
    const chosenSerial = selectedSerial();
    const wipe = !isKeepDataChecked();
    const zipHint = chosenZip ? `\n指定包：${chosenZip}` : "";
    const serHint = chosenSerial ? `\n目标设备序列号：${chosenSerial}` : "";
    const dataHint = wipe ? "清空全部用户数据" : "⚠️ 保留用户数据（Dirty Flash，仅限同系统升级）";
    if(!confirm(`命令行刷机：将用本地 fastboot.exe 刷入 ${osLabel} 镜像。\n数据策略：${dataHint}${zipHint}${serHint}\n请确认：①手机在 Fastboot 模式并插线；②已释放 WebUSB。\n开始？`)) return;

    wrap.classList.remove("hidden");
    cliBtn.disabled = true;
    fill.style.width = "0%";
    ptxt.textContent = "启动中…";
    poll._n = 0;
    try{
      const r = await fetch("/api/flash-stock", {
        method: "POST",
        headers: {"Content-Type":"application/json"},
        body: JSON.stringify({
          wipe: wipe,
          os: osVal,
          zipFile: chosenZip,
          serial: chosenSerial,
        })
      });
      const j = await r.json();
      if(!j.ok){
        ptxt.textContent = "无法启动：" + (j.error || "");
        cliBtn.disabled = false;
        return;
      }
      log(`🖥️ 命令行刷入 ${osLabel} 已启动，开始轮询进度…`);
      polling = true;
      poll();
    }catch(e){
      ptxt.textContent = "启动失败：" + e.message;
      log("启动命令行刷机失败：" + e.message);
      cliBtn.disabled = false;
    }
  });
})();

/* ========== Magisk / KernelSU Root 修补助手 ========== */
(function(){
  const extBtn = document.getElementById("rootExtractPushBtn");
  const flsBtn = document.getElementById("rootFlashPatchedBtn");
  const partSel = document.getElementById("rootPartSelect");
  const statusEl = document.getElementById("rootStatus");
  if(!extBtn || !flsBtn) return;

  extBtn.addEventListener("click", async ()=>{
    const osVal = (document.querySelector('input[name="os"]:checked') || {}).value || "stock";
    statusEl.innerHTML = "⏳ 正在提取镜像并推送到手机 /sdcard/Download/…";
    extBtn.disabled = true;
    try{
      const r = await fetch("/api/root/extract-push", {
        method: "POST",
        headers: {"Content-Type":"application/json"},
        body: JSON.stringify({
          os: osVal,
          zipFile: selectedZipFile(),
          serial: selectedSerial(),
        })
      });
      const j = await r.json();
      (j.logs || []).forEach(l=>log("〔Root〕" + l));
      if(j.ok){
        if(partSel && j.partition) partSel.value = j.partition;
        statusEl.innerHTML = `✅ 已提取 <code>${esc(j.partition)}.img</code> 并推送到手机 <code>${esc(j.remotePath)}</code>。<br><small>请在手机上打开 Magisk / KernelSU 选择该文件修补，完成后点下方「拉取并刷入修补镜像」。</small>`;
      } else {
        statusEl.innerHTML = `❌ 提取/推送失败：${esc(j.error || "未知错误")}`;
      }
    }catch(e){
      statusEl.innerHTML = `❌ 请求失败：${esc(e.message)}`;
    }finally{
      extBtn.disabled = false;
    }
  });

  let polling = false, nline = 0;
  async function poll(){
    try{
      const r = await fetch("/api/flash-progress", {cache:"no-store"});
      const s = await r.json();
      if(s.lines){
        for(let i = nline; i < s.lines.length; i++) log("〔Root刷入〕" + s.lines[i]);
        nline = s.lines.length;
      }
      if(s.done){
        polling = false;
        statusEl.innerHTML = s.ok
          ? "✅ <b>修补镜像刷入完成！</b>请在手机上选 Start 重启进入系统确认 Root 状态。"
          : `❌ 刷入失败：${esc(s.error || "见日志")}`;
        flsBtn.disabled = false;
        return;
      }
    }catch(e){
      log("Root 轮询失败：" + e.message);
    }
    if(polling) setTimeout(poll, 1000);
  }

  flsBtn.addEventListener("click", async ()=>{
    const part = partSel ? partSel.value : "init_boot";
    if(!confirm(`将自动拉取手机 /sdcard/Download/ 中最新的 *patched*.img，并刷入 ${part} 分区。\n请确保已在手机上完成修补并已释放 WebUSB。\n继续？`)) return;
    statusEl.innerHTML = `⏳ 正在拉取修补镜像并刷入 ${esc(part)}…`;
    flsBtn.disabled = true;
    nline = 0;
    try{
      const r = await fetch("/api/root/flash-patched", {
        method: "POST",
        headers: {"Content-Type":"application/json"},
        body: JSON.stringify({
          partition: part,
          serial: selectedSerial(),
        })
      });
      const j = await r.json();
      if(!j.ok){
        statusEl.innerHTML = `❌ 无法启动：${esc(j.error || "")}`;
        flsBtn.disabled = false;
        return;
      }
      polling = true;
      poll();
    }catch(e){
      statusEl.innerHTML = `❌ 启动失败：${esc(e.message)}`;
      flsBtn.disabled = false;
    }
  });
})();

/* ========== 命令行上锁 ========== */
(function(){
  const btn = document.getElementById("cliLockBtn");
  if(!btn) return;
  const wrap = document.getElementById("lockProgressWrap");
  const txt = document.getElementById("lockProgressText");
  let polling = false, nline = 0;

  async function poll(){
    try{
      const r = await fetch("/api/flash-progress", {cache:"no-store"});
      const s = await r.json();
      if(s.lines){
        for(let i = nline; i < s.lines.length; i++) log("〔上锁〕" + s.lines[i]);
        nline = s.lines.length;
      }
      if(s.done){
        polling = false;
        txt.textContent = s.ok ? "✅ 上锁命令已完成（请在手机上确认过）。" : ("❌ 失败：" + (s.error || "见日志"));
        btn.disabled = false;
        return;
      }
    }catch(e){
      log("上锁轮询失败：" + e.message);
    }
    if(polling) setTimeout(poll, 1000);
  }

  btn.addEventListener("click", async ()=>{
    if(!confirm("【防变砖确认 1/2】你是否已经让手机重启、确认能正常进入系统？\n没验证开机就上锁极易变砖！没验证请点取消。")) return;
    if(!confirm("【防变砖确认 2/2】命令行上锁会清空数据。\n请确认：①手机在 Fastboot 模式并插线；②已点「释放设备」断开 WebUSB。\n点确定后【立刻看手机屏幕】用音量键选 Lock the bootloader、电源键确认！\n确定上锁？")) return;
    wrap.classList.remove("hidden");
    txt.textContent = "发送上锁命令…请看手机屏幕确认";
    btn.disabled = true;
    nline = 0;
    try{
      const r = await fetch("/api/lock", {
        method: "POST",
        headers: {"Content-Type":"application/json"},
        body: JSON.stringify({serial: selectedSerial()})
      });
      const j = await r.json();
      if(!j.ok){
        txt.textContent = "无法启动：" + (j.error || "");
        btn.disabled = false;
        return;
      }
      log("🔒 命令行上锁已启动，请在手机上确认…");
      polling = true;
      poll();
    }catch(e){
      txt.textContent = "启动失败：" + e.message;
      btn.disabled = false;
    }
  });
})();

/* ========== 验证系统（adb 读版本）========== */
(function(){
  const btn = document.getElementById("verifyBtn");
  if(!btn) return;
  const res = document.getElementById("verifyResult");
  btn.addEventListener("click", async ()=>{
    res.innerHTML = "⏳ 正在用 adb 读取系统信息…（需手机已进系统并开 USB 调试授权）";
    btn.disabled = true;
    try{
      const q = selectedSerial() ? ("?serial=" + encodeURIComponent(selectedSerial())) : "";
      const r = await fetch("/api/verify-system" + q, {cache:"no-store"});
      const j = await r.json();
      (j.logs || []).forEach(l=>log("〔验证〕" + l));
      if(j.ok){
        const info = j.info || {};
        if(info._serial){
          verifiedDevicesMap[info._serial] = {serial:info._serial, codename:info._codename, system:info._system, sysKey:info._sysKey || "unknown", android:info._android};
        }
        updateDirtyFlashGuard();
        res.innerHTML = "✅ <b>系统验证通过！</b><br>" +
          "设备：<code>" + esc(info._codename || "?") + "</code>（<code>" + esc(info._serial || "?") + "</code>）　系统：<b>" + esc(info._system || "?") + "</b>　Android " + esc(info._android || "?") + "<br>" +
          "<small>版本号：<code>" + esc(info["ro.build.display.id"] || "?") + "</code><br>" +
          "安全补丁：<code>" + esc(info["ro.build.version.security_patch"] || "?") + "</code>　" +
          "verifiedboot：<code>" + esc(info["ro.boot.verifiedbootstate"] || "?") + "</code></small><br>" +
          "<span style='color:var(--ok)'>系统能正常运行，现在可以安全上锁了。</span>";
        const cl = document.getElementById("cliLockBtn"); if(cl) cl.disabled = false;
        const wl = document.getElementById("lockBtn"); if(wl) wl.disabled = false;
        log("✅ 系统验证通过：" + (info._system || "") + " / Android " + (info._android || ""));
      } else {
        res.innerHTML = "❌ 未验证到系统：<br><small>" + esc(j.error || "未知错误") + "</small><br>" +
          "请确认：①手机已重启【进入系统】；②开了 USB 调试；③插线后手机弹框点了【允许】。然后重试。";
        log("❌ 验证失败：" + (j.error || ""));
      }
    }catch(e){
      res.innerHTML = "❌ 调用验证接口失败（需用 serve.bat / server.py 启动服务）：" + esc(e.message);
      log("验证接口失败：" + e.message);
    }finally{
      btn.disabled = false;
    }
  });
})();

/* ========== 本地镜像状态面板 & 刷机历史快照面板 ========== */
(function(){
  const body = document.getElementById("statusBody");
  const upd = document.getElementById("statusUpdated");
  const btn = document.getElementById("refreshStatusBtn");
  if(!body) return;
  async function render(){
    body.innerHTML = "读取中…";
    MANIFEST = null;
    const m = await loadManifest();
    if(!m || (!m.graphene && !m.stock && !m.lib)){
      body.innerHTML = "尚无本地镜像清单。请先运行「更新镜像」（update_images.py）或命令行刷机前放入镜像。";
      upd.textContent = "";
      return;
    }
    upd.textContent = m.updated ? ("· 更新于 " + m.updated) : "";
    let rows = [];
    const names = m.names || {};
    const g = m.graphene || {}, s = m.stock || {};
    const codes = new Set([...Object.keys(g), ...Object.keys(s)]);
    for(const c of codes){
      const nm = names[c] ? (names[c] + "（" + c + "）") : c;
      const gv = g[c] ? g[c].version : "—";
      const sv = s[c] ? (s[c].ver || "有") : "—";
      rows.push(
        "<tr><td style='padding:3px 10px 3px 0'>" + esc(nm) + "</td>" +
        "<td style='padding:3px 16px 3px 0'>GrapheneOS: <b style='color:var(--text)'>" + esc(gv) + "</b></td>" +
        "<td>原厂: <b style='color:var(--text)'>" + esc(sv) + "</b></td></tr>"
      );
    }
    let libLine = m.lib
      ? ("刷机库 fastboot.js：已就绪（" + ((m.lib.size / 1024) | 0) + " KB）")
      : "刷机库：未下载（联网刷机时自动下）";
    body.innerHTML = (rows.length ? "<table style='border-collapse:collapse'>" + rows.join("") + "</table>" : "（清单里暂无机型镜像记录）")
      + "<div style='margin-top:8px;font-size:12px'>" + esc(libLine) + "</div>";
  }
  if(btn) btn.addEventListener("click", render);
  render();

  // ---- 机型订阅列表可视化维护（devices.txt）----
  const chipsWrap = document.getElementById("devChipsWrap");
  const devAutoChk = document.getElementById("devAutoChk");
  const devAddSel = document.getElementById("devAddSelect");
  const devCustomIn = document.getElementById("devCustomInput");
  const devAddBtn = document.getElementById("devAddBtn");
  let subscribedState = { auto: false, devices: [], names: {} };

  function renderSubscribedDevices(){
    if(!chipsWrap) return;
    if(devAutoChk) devAutoChk.checked = !!subscribedState.auto;
    const list = subscribedState.devices || [];
    const names = subscribedState.names || {};
    if(!list.length && !subscribedState.auto){
      chipsWrap.innerHTML = "<span style='font-size:12.5px;color:var(--muted)'>暂无固定订阅机型，请从下方添加。</span>";
    } else {
      chipsWrap.innerHTML = list.map(c => {
        const label = names[c] ? `${names[c]} (${c})` : c;
        return `<span class="dev-chip"><span>${esc(label)}</span><button type="button" data-del-dev="${esc(c)}" title="移除此机型">×</button></span>`;
      }).join("");
      chipsWrap.querySelectorAll("button[data-del-dev]").forEach(b=>{
        b.addEventListener("click", ()=>mutateDevices({action:"remove", codename:b.getAttribute("data-del-dev")}));
      });
    }

    if(devAddSel){
      const prev = devAddSel.value;
      devAddSel.innerHTML = '<option value="">从已知 Pixel 字典选择添加…</option>';
      Object.entries(names).sort((a,b)=>String(a[1]).localeCompare(String(b[1]))).forEach(([code, nm])=>{
        if(!list.includes(code)){
          const o = document.createElement("option");
          o.value = code;
          o.textContent = `${nm} (${code})`;
          devAddSel.appendChild(o);
        }
      });
      if(prev) devAddSel.value = prev;
    }
  }

  async function loadSubscribedDevices(){
    try{
      const r = await fetch("/api/devices", {cache:"no-store"});
      if(!r.ok) return;
      const j = await r.json();
      if(j.ok){
        subscribedState = { auto: !!j.auto, devices: j.devices || [], names: j.names || {} };
        renderSubscribedDevices();
      }
    }catch(_){}
  }

  async function mutateDevices(payload){
    try{
      const r = await fetch("/api/devices", {
        method: "POST",
        headers: {"Content-Type":"application/json"},
        body: JSON.stringify(payload)
      });
      const j = await r.json();
      if(j.ok){
        subscribedState = { auto: !!j.auto, devices: j.devices || [], names: j.names || {} };
        renderSubscribedDevices();
        log("📱 已更新订阅机型列表：" + (subscribedState.auto ? "[auto全系] " : "") + subscribedState.devices.join(", "));
      } else {
        log("⚠️ 更新机型列表失败：" + (j.error || ""));
      }
    }catch(e){
      log("更新机型列表异常：" + e.message);
    }
  }

  if(devAutoChk) devAutoChk.addEventListener("change", ()=>mutateDevices({action:"auto", enabled:devAutoChk.checked}));
  if(devAddBtn) devAddBtn.addEventListener("click", ()=>{
    const code = ((devCustomIn && devCustomIn.value.trim()) || (devAddSel && devAddSel.value) || "").toLowerCase();
    if(!code) return;
    if(devCustomIn) devCustomIn.value = "";
    if(devAddSel) devAddSel.value = "";
    mutateDevices({action:"add", codename:code});
  });

  window.checkAndOfferSubscribeDevice = function(codename, displayName){
    if(!codename || subscribedState.auto || (subscribedState.devices || []).includes(codename)) return;
    const info = $("deviceInfo");
    if(!info || info.querySelector("[data-sub-now]")) return;
    const wrap = document.createElement("div");
    wrap.style.marginTop = "8px";
    const btnSub = document.createElement("button");
    btnSub.className = "btn";
    btnSub.style.cssText = "padding:4px 10px;font-size:12.5px;margin:0";
    btnSub.setAttribute("data-sub-now", "1");
    btnSub.textContent = `➕ 将 ${displayName ? displayName + " (" + codename + ")" : codename} 加入本地自动维护列表`;
    btnSub.addEventListener("click", async ()=>{
      await mutateDevices({action:"add", codename});
      wrap.innerHTML = `<small style="color:var(--ok)">✅ 已加入维护列表，后续更新将自动拉取该机型镜像。</small>`;
    });
    wrap.appendChild(btnSub);
    info.appendChild(wrap);
  };

  loadSubscribedDevices();

  // ---- 立即更新镜像（--update）与自定义定时任务（--schedule）控制 ----
  const updBtn = document.getElementById("updateNowBtn");
  const forceChk = document.getElementById("forceUpdateChk");
  const updMsg = document.getElementById("updateProgressWrap");
  const schedTxt = document.getElementById("schedStateText");
  const schedFreqSel = document.getElementById("schedFreqSel");
  const schedDaySel = document.getElementById("schedDaySel");
  const schedTimeIn = document.getElementById("schedTimeInput");
  const schedOnBtn = document.getElementById("schedEnableBtn");
  const schedOffBtn = document.getElementById("schedDisableBtn");

  function syncScheduleInputsVisibility(){
    if(!schedFreqSel) return;
    const v = schedFreqSel.value;
    if(schedDaySel) schedDaySel.classList.toggle("hidden", v !== "WEEKLY");
    if(schedTimeIn) schedTimeIn.classList.toggle("hidden", v === "ONLOGON");
  }
  if(schedFreqSel) schedFreqSel.addEventListener("change", syncScheduleInputsVisibility);
  syncScheduleInputsVisibility();

  async function refreshScheduleStatus(){
    if(!schedTxt) return;
    try{
      const r = await fetch("/api/schedule-status", {cache:"no-store"});
      const j = await r.json();
      if(j.ok){
        schedTxt.textContent = j.message;
        schedTxt.style.color = j.enabled ? "var(--ok)" : "var(--muted)";
        if(j.config){
          if(schedFreqSel && j.config.freq) schedFreqSel.value = j.config.freq;
          if(schedDaySel && j.config.day) schedDaySel.value = j.config.day;
          if(schedTimeIn && j.config.time) schedTimeIn.value = j.config.time;
          if(forceChk && typeof j.config.force === "boolean") forceChk.checked = j.config.force;
          syncScheduleInputsVisibility();
        }
      } else {
        schedTxt.textContent = j.message || "不可用";
      }
    }catch(_){
      schedTxt.textContent = "需通过 serve.bat / PixelFlasher.exe 启动服务";
    }
  }
  refreshScheduleStatus();

  async function setSchedule(action){
    if(schedOnBtn) schedOnBtn.disabled = true;
    if(schedOffBtn) schedOffBtn.disabled = true;
    try{
      const payload = {
        action,
        freq: schedFreqSel ? schedFreqSel.value : "WEEKLY",
        day: schedDaySel ? schedDaySel.value : "SUN",
        time: schedTimeIn ? schedTimeIn.value : "03:00",
        force: !!(forceChk && forceChk.checked),
      };
      const r = await fetch("/api/schedule", {
        method: "POST",
        headers: {"Content-Type":"application/json"},
        body: JSON.stringify(payload)
      });
      const j = await r.json();
      log((j.ok ? "⏰ " : "⚠️ ") + (j.message || j.error || ""));
      if(!j.ok) alert(j.message || j.error || "操作失败");
      await refreshScheduleStatus();
    }catch(e){
      log("设置计划任务失败：" + e.message);
    }finally{
      if(schedOnBtn) schedOnBtn.disabled = false;
      if(schedOffBtn) schedOffBtn.disabled = false;
    }
  }
  if(schedOnBtn) schedOnBtn.addEventListener("click", ()=>setSchedule("create"));
  if(schedOffBtn) schedOffBtn.addEventListener("click", ()=>setSchedule("remove"));

  let updPolling = false, updLineIdx = 0;
  async function pollUpdate(){
    try{
      const r = await fetch("/api/flash-progress", {cache:"no-store"});
      const s = await r.json();
      if(s.lines){
        for(let i = updLineIdx; i < s.lines.length; i++){
          log("〔更新〕" + s.lines[i]);
          if(updMsg) updMsg.textContent = "⏳ " + s.lines[i];
        }
        updLineIdx = s.lines.length;
      }
      if(s.done){
        updPolling = false;
        if(updMsg){
          updMsg.textContent = s.ok ? "✅ 镜像与工具检查更新完成！" : ("❌ 更新异常：" + (s.error || "见运行日志"));
          updMsg.style.color = s.ok ? "var(--ok)" : "var(--danger)";
        }
        if(updBtn) updBtn.disabled = false;
        render();
        return;
      }
    }catch(e){
      log("轮询更新状态失败：" + e.message);
    }
    if(updPolling) setTimeout(pollUpdate, 1000);
  }

  if(updBtn) updBtn.addEventListener("click", async ()=>{
    const forceDownload = !!(forceChk && forceChk.checked);
    updBtn.disabled = true;
    updLineIdx = 0;
    if(updMsg){
      updMsg.classList.remove("hidden");
      updMsg.style.color = "var(--accent)";
      updMsg.textContent = "⏳ 正在启动镜像仓库更新检查…";
    }
    try{
      const r = await fetch("/api/update-images", {
        method: "POST",
        headers: {"Content-Type":"application/json"},
        body: JSON.stringify({forceDownload})
      });
      const j = await r.json();
      if(!j.ok){
        if(updMsg){ updMsg.textContent = "无法启动：" + (j.error || ""); updMsg.style.color = "var(--danger)"; }
        updBtn.disabled = false;
        return;
      }
      log("⬇️ 已启动本地镜像仓库更新（详细进度见日志）…");
      updPolling = true;
      pollUpdate();
    }catch(e){
      if(updMsg){ updMsg.textContent = "启动失败：" + e.message; updMsg.style.color = "var(--danger)"; }
      updBtn.disabled = false;
    }
  });
})();

window.renderHistory = async function(){
  const box = document.getElementById("historyBody");
  if(!box) return;
  try{
    const r = await fetch("/api/history", {cache:"no-store"});
    if(!r.ok) return;
    const j = await r.json();
    const list = j.history || [];
    if(!list.length){
      box.innerHTML = "<div style='color:var(--muted);font-size:13px'>暂无历史刷机记录。每次完成命令行刷机后会自动记录快照。</div>";
      return;
    }
    box.innerHTML = list.map((h, idx) => {
      const badge = h.ok ? "✅ 成功" : "❌ 失败";
      const wipeTag = h.wipe ? "清空数据" : "保留数据";
      const actBtn = h.exists
        ? `<button class="btn" style="padding:4px 10px;font-size:12px;margin:0" data-hidx="${idx}">↩ 载入此镜像</button>`
        : `<span style="font-size:12px;color:var(--muted)">（文件已移除）</span>`;
      return `<div class="hist-row">
        <div>
          <b>${esc(badge)}</b> · <code>${esc(h.product)}</code>（${esc(h.serial || "?")}） → <b>${esc(h.os)}</b>（${esc(wipeTag)}）<br>
          <small style="color:var(--muted)">${esc(h.time)} · 镜像：<code>${esc(h.zipFile)}</code> · 槽位 ${esc(h.slotBefore)}→${esc(h.slotAfter)}</small>
        </div>
        <div>${actBtn}</div>
      </div>`;
    }).join("");

    box.querySelectorAll("button[data-hidx]").forEach(b=>{
      b.addEventListener("click", ()=>{
        const item = list[parseInt(b.getAttribute("data-hidx"), 10)];
        if(!item) return;
        const radio = document.querySelector(`input[name="os"][value="${item.os}"]`);
        if(radio){ radio.checked = true; refreshOsUI(); }
        const zipSel = $("cliZipSelect");
        if(zipSel && item.zipFile){
          if(![...zipSel.options].some(o=>o.value === item.zipFile)){
            const o = document.createElement("option");
            o.value = item.zipFile;
            o.textContent = `${item.zipFile}（历史快照）`;
            zipSel.appendChild(o);
          }
          zipSel.value = item.zipFile;
        }
        const serSel = $("cliSerialSelect");
        if(serSel && item.serial && [...serSel.options].some(o=>o.value === item.serial)){
          serSel.value = item.serial;
        }
        log(`↩ 已从历史快照载入配置：${item.os} / ${item.zipFile}`);
        window.runPreflight(false);
        const card = $("cliStockWrap");
        if(card) card.scrollIntoView({behavior:"smooth"});
      });
    });
  }catch(_){}
};

(async ()=>{
  await checkEnv();
  log("页面就绪。请把手机进入 Fastboot 模式后连接，或直接查看干跑预检清单。");
  window.runPreflight(false);
  window.renderHistory();
})();
