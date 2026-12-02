/* =======================================================================
 *  flash_engine.js —— 手动接管的原厂刷写引擎（路线 B）
 * ======================================================================= */

async function extractEntryToIdbChunks(entry, key, onProgress, log){
  const CHUNK = 256 * 1024 * 1024;
  let parts = [];
  let partsLen = 0;
  let chunkIndex = 0;
  let total = 0;
  const flush = async ()=>{
    if(partsLen === 0) return;
    const blob = new Blob(parts, {type:"application/octet-stream"});
    await idbPut(key + "#" + chunkIndex, blob);
    chunkIndex++; parts = []; partsLen = 0;
  };
  class ChunkWriter extends zipjs.Writer {
    constructor(){ super(); this.size = 0; }
    async writeUint8Array(data){
      parts.push(new Uint8Array(data));
      partsLen += data.length; total += data.length; this.size += data.length;
      if(partsLen >= CHUNK) await flush();
    }
    async getData(){ return null; }
  }
  await entry.getData(new ChunkWriter(), { onprogress:(b,l)=>{ if(onProgress && l) onProgress(b/l); } });
  await flush();
  log && log("    " + key + " 已分 " + chunkIndex + " 块存入 IndexedDB，共 " + (total/1e9).toFixed(2) + " GB");
  return { key, chunks: chunkIndex, size: total };
}

function buildSparseSegment(blockSize, totalBlocks, startBlock, dataU8){
  const FILE_HEADER_SIZE = 28, CHUNK_HEADER_SIZE = 12;
  const RAW_CHUNK = 0xcac1, SKIP_CHUNK = 0xcac3;
  if(dataU8.length % blockSize !== 0) throw new Error("段长度未对齐 blockSize");
  const dataBlocks = dataU8.length / blockSize;
  let chunkCount = 1;
  if(startBlock > 0) chunkCount++;
  const tailBlocks = totalBlocks - startBlock - dataBlocks;
  if(tailBlocks > 0) chunkCount++;

  const header = new Uint8Array(FILE_HEADER_SIZE);
  const hv = new DataView(header.buffer);
  hv.setUint32(0, 0xed26ff3a, true);
  hv.setUint16(4, 1, true);
  hv.setUint16(6, 0, true);
  hv.setUint16(8, FILE_HEADER_SIZE, true);
  hv.setUint16(10, CHUNK_HEADER_SIZE, true);
  hv.setUint32(12, blockSize, true);
  hv.setUint32(16, totalBlocks, true);
  hv.setUint32(20, chunkCount, true);
  hv.setUint32(24, 0, true);

  const parts = [header];
  if(startBlock > 0){
    const ch = new Uint8Array(CHUNK_HEADER_SIZE); const cv = new DataView(ch.buffer);
    cv.setUint16(0, SKIP_CHUNK, true); cv.setUint16(2, 0, true);
    cv.setUint32(4, startBlock, true); cv.setUint32(8, CHUNK_HEADER_SIZE, true);
    parts.push(ch);
  }
  {
    const ch = new Uint8Array(CHUNK_HEADER_SIZE); const cv = new DataView(ch.buffer);
    cv.setUint16(0, RAW_CHUNK, true); cv.setUint16(2, 0, true);
    cv.setUint32(4, dataBlocks, true); cv.setUint32(8, CHUNK_HEADER_SIZE + dataU8.length, true);
    parts.push(ch); parts.push(dataU8);
  }
  if(tailBlocks > 0){
    const ch = new Uint8Array(CHUNK_HEADER_SIZE); const cv = new DataView(ch.buffer);
    cv.setUint16(0, SKIP_CHUNK, true); cv.setUint16(2, 0, true);
    cv.setUint32(4, tailBlocks, true); cv.setUint32(8, CHUNK_HEADER_SIZE, true);
    parts.push(ch);
  }
  return new Blob(parts, {type:"application/octet-stream"});
}

async function flashRawChunked(device, partition, info, blockSize, log, setStatus, onProgress){
  const totalSize = info.size;
  if(totalSize % blockSize !== 0) throw new Error(partition + " 大小未对齐 " + blockSize + "（" + totalSize + "）");

  const bigBlob = await idbChunksToBlob(info);
  const headBuf = await bigBlob.slice(0, 4).arrayBuffer();
  const magic = new DataView(headBuf).getUint32(0, true);
  if(magic === 0xed26ff3a){
    throw new Error(`${partition} 本身已是 sparse 镜像，当前分段引擎仅支持 RAW 镜像，请改用「命令行刷机」。`);
  }

  let maxDl = 256 * 1024 * 1024;
  try{
    const rawMax = await device.getVariable("max-download-size");
    const parsed = parseInt(rawMax, 16) || parseInt(rawMax, 10);
    if(parsed && parsed > 16 * 1024 * 1024) maxDl = parsed;
  }catch(_){}

  const SEG = Math.min(256 * 1024 * 1024, maxDl - 1024 * 1024);
  const segBlocks = Math.floor(SEG / blockSize);
  const segBytes = segBlocks * blockSize;
  const totalBlocks = totalSize / blockSize;
  log(`${partition}: 共 ${(totalSize/1e9).toFixed(2)}GB，max-download-size=${(maxDl/1e6).toFixed(0)}MB，分 ${Math.ceil(totalSize/segBytes)} 段刷入。`);

  let off = 0, seg = 0;
  while(off < totalSize){
    const thisBytes = Math.min(segBytes, totalSize - off);
    setStatus(`刷 ${partition} 第 ${seg+1} 段（偏移 ${(off/1e9).toFixed(2)}GB）…`);
    const segBuf = await bigBlob.slice(off, off + thisBytes).arrayBuffer();
    const sparse = buildSparseSegment(blockSize, totalBlocks, off / blockSize, new Uint8Array(segBuf));
    const sparseBuf = await sparse.arrayBuffer();
    await device.upload(partition, sparseBuf, (p)=>onProgress(partition, (off/totalSize)+(p*thisBytes/totalSize)));
    await device.runCommand("flash:" + partition);
    log(`  ${partition} 段 ${seg+1} 已刷（${((off+thisBytes)/totalSize*100).toFixed(0)}%）`);
    off += thisBytes; seg++;
  }
  log(`${partition} 全部 ${seg} 段刷入完成。`);
}

async function idbChunksToBlob(info){
  const parts = [];
  for(let i = 0; i < info.chunks; i++){
    const b = await idbGet(info.key + "#" + i);
    if(b) parts.push(b);
  }
  return new Blob(parts, {type:"application/octet-stream"});
}

async function idbDelChunks(info){
  for(let i = 0; i < info.chunks; i++){
    try{
      const db = await idbOpen();
      await new Promise(r=>{
        const tx = db.transaction("imgs", "readwrite");
        tx.objectStore("imgs").delete(info.key + "#" + i);
        tx.oncomplete = ()=>r();
        tx.onerror = ()=>r();
      });
      db.close();
    }catch(_){}
  }
}

function idbOpen(){
  return new Promise((res,rej)=>{
    const r = indexedDB.open("pf_flash_cache", 1);
    r.onupgradeneeded = ()=>{ r.result.createObjectStore("imgs"); };
    r.onsuccess = ()=>res(r.result);
    r.onerror = ()=>rej(r.error);
  });
}
async function idbPut(key, blob){
  const db = await idbOpen();
  await new Promise((res,rej)=>{
    const tx = db.transaction("imgs", "readwrite");
    tx.objectStore("imgs").put(blob, key);
    tx.oncomplete = ()=>res();
    tx.onerror = ()=>rej(tx.error);
  });
  db.close();
}
async function idbGet(key){
  const db = await idbOpen();
  const v = await new Promise((res,rej)=>{
    const tx = db.transaction("imgs", "readonly");
    const rq = tx.objectStore("imgs").get(key);
    rq.onsuccess = ()=>res(rq.result);
    rq.onerror = ()=>rej(rq.error);
  });
  db.close();
  return v;
}
async function idbClear(){
  try{
    const db = await idbOpen();
    await new Promise((res)=>{
      const tx = db.transaction("imgs", "readwrite");
      tx.objectStore("imgs").clear();
      tx.oncomplete = ()=>res();
      tx.onerror = ()=>res();
    });
    db.close();
  }catch(_){}
}

let zipjs = null;
function loadScript(src){
  return new Promise((resolve, reject)=>{
    const s = document.createElement("script");
    s.src = src;
    s.onload = ()=>resolve();
    s.onerror = ()=>reject(new Error("script load failed: " + src));
    document.head.appendChild(s);
  });
}
function pickZip(obj){
  if(!obj) return null;
  if(typeof obj.ZipReader === "function" && typeof obj.BlobReader === "function") return obj;
  if(obj.default && typeof obj.default.ZipReader === "function") return obj.default;
  return null;
}
async function loadZipLib(log){
  if(zipjs) return zipjs;
  const umd = [
    "https://cdn.jsdelivr.net/npm/@zip.js/zip.js@2.7.52/dist/zip-full.min.js",
    "https://unpkg.com/@zip.js/zip.js@2.7.52/dist/zip-full.min.js",
  ];
  for(const url of umd){
    try{
      log && log("加载 zip.js(UMD)：" + url);
      await loadScript(url);
      const cand = pickZip(window.zip) || pickZip(window.zipjs);
      if(cand){
        zipjs = cand;
        try{ cand.configure && cand.configure({useWebWorkers:false}); }catch(_){}
        log && log("✅ zip.js 已就绪(全局)。");
        return zipjs;
      }
    }catch(e){ log && log("UMD 源失败：" + e.message); }
  }
  const esm = ["https://cdn.jsdelivr.net/npm/@zip.js/zip.js@2.7.52/+esm", "https://esm.sh/@zip.js/zip.js@2.7.52"];
  for(const url of esm){
    try{
      log && log("加载 zip.js(ESM)：" + url);
      const mod = await import(/* @vite-ignore */ url);
      const cand = pickZip(mod);
      if(cand){
        zipjs = cand;
        try{ cand.configure && cand.configure({useWebWorkers:false}); }catch(_){}
        log && log("✅ zip.js 已就绪(ESM)。");
        return zipjs;
      }
    }catch(e){ log && log("ESM 源失败：" + e.message); }
  }
  throw new Error("无法加载 zip.js（需要联网；若内网断网请改用「命令行刷机」）");
}

async function readZipEntries(blob){
  const reader = new zipjs.ZipReader(new zipjs.BlobReader(blob));
  const entries = await reader.getEntries();
  const map = new Map();
  for(const e of entries){ if(!e.directory) map.set(e.filename, e); }
  return { reader, entries, map };
}
async function entryToBlob(entry){
  return await entry.getData(new zipjs.BlobWriter("application/octet-stream"));
}
async function entryToText(entry){
  return await entry.getData(new zipjs.TextWriter());
}

function findImg(map, imageName){
  const re = new RegExp("(?:^|/)" + imageName + "(?:-.+)?\\.img$");
  for(const [name, entry] of map){ if(re.test(name)) return entry; }
  return null;
}
function findByExact(map, exact){
  for(const [name, entry] of map){ if(name === exact || name.endsWith("/" + exact)) return entry; }
  return null;
}
function findByPattern(map, re){
  for(const [name, entry] of map){ if(re.test(name)) return entry; }
  return null;
}

const BOOT_CRITICAL = ["boot","dt","dtbo","init_boot","pvmfw","recovery","vbmeta_system","vbmeta_vendor","vbmeta","vendor_boot","vendor_kernel_boot"];
const SYSTEM_IMAGES = ["odm","odm_dlkm","product","system_dlkm","system_ext","system","vendor_dlkm","vendor"];
const sleep = (ms)=>new Promise(r=>setTimeout(r,ms));

async function waitForMode(device, wantUserspace, log, setStatus, manualConnect){
  const want = wantUserspace ? "yes" : "no";
  const label = wantUserspace ? "fastbootd" : "bootloader";
  log(`等待设备进入 ${label} 模式…（设备会重启，可能短暂黑屏，属正常）`);
  for(let i = 0; i < 60; i++){
    await sleep(2000);
    try{
      if(!device.isConnected){
        try{ await device.connect(); }catch(_){}
      }
      if(device.isConnected){
        const us = await device.getVariable("is-userspace");
        if(us === want){ log(`✅ 已进入 ${label} 模式。`); return true; }
        else { log(`当前 is-userspace=${us}，继续等 ${label}…`); }
      }
    }catch(_){}
    if(i === 8){
      setStatus(`设备切换到 ${label} 较慢。若浏览器弹出设备选择框，请选中你的 Pixel；若手机黑屏，可短按电源键唤醒。`);
      log("提示：如弹出设备选择框请手动选中设备；手机黑屏可短按电源键。");
      if(manualConnect){ try{ await manualConnect(); }catch(_){} }
    }
  }
  log(`⛔ 等待 ${label} 超时。`);
  return false;
}

async function flashOne(device, entry, partition, log, onProgress){
  log(`→ 解包并刷入 ${partition} …`);
  const blob = await entryToBlob(entry);
  await device.flashBlob(partition, blob, (p)=>onProgress(partition, p));
  log(`  ${partition} 完成。`);
}

async function flashFactoryManual(device, blob, wipe, ctx){
  const { log, setStatus, onProgress, manualConnect } = ctx;
  await loadZipLib(log);

  let outer = null, inner = null;
  try{
    log("解包外层 zip（流式，不整体载入内存）…");
    outer = await readZipEntries(blob);

    let e = findImg(outer.map, "bootloader");
    if(e){
      await flashOne(device, e, "bootloader", log, onProgress);
      log("重启到 bootloader 以应用…");
      try{ await device.reboot("bootloader", false); }catch(_){}
      if(!await waitForMode(device, false, log, setStatus, manualConnect)) throw new Error("刷 bootloader 后未能回到 bootloader 模式");
    } else log("（zip 内无 bootloader 包，跳过）");

    e = findImg(outer.map, "radio");
    if(e){
      await flashOne(device, e, "radio", log, onProgress);
      log("重启到 bootloader 以应用…");
      try{ await device.reboot("bootloader", false); }catch(_){}
      if(!await waitForMode(device, false, log, setStatus, manualConnect)) throw new Error("刷 radio 后未能回到 bootloader 模式");
    } else log("（zip 内无 radio 包，跳过）");

    try{
      const ss = await device.getVariable("snapshot-update-status");
      if(ss && ss !== "none") await device.runCommand("snapshot-update:cancel");
    }catch(_){}

    log("查找嵌套 image-*.zip…");
    let imgZipEntry = findByPattern(outer.map, /(?:^|\/)image-.+\.zip$/);
    if(!imgZipEntry) throw new Error("zip 内找不到 image-*.zip（这不是传统 factory 结构，无法用本引擎刷）");
    let imagesBlob = await entryToBlob(imgZipEntry);
    inner = await readZipEntries(imagesBlob);

    let ai = findByExact(inner.map, "android-info.txt");
    if(ai){
      try{
        const aiTxt = await entryToText(ai);
        const m = aiTxt.match(/require\s+board=(\S+)/);
        const prod = await device.getVariable("product");
        if(m && prod && !m[1].split("|").includes(prod)){
          throw new Error(`镜像机型(${m[1]})与已连接设备(${prod})不符，已阻止刷入！`);
        }
        log(`已校验 android-info.txt（机型 ${prod || "?"} 匹配）。`);
      }catch(err){
        if(String(err.message).includes("不符")) throw err;
        log("读取 android-info.txt 跳过：" + err.message);
      }
    }

    async function getImg(name){
      const en = findImg(inner.map, name);
      if(!en) return null;
      const b = await entryToBlob(en);
      try{
        const buf = await b.arrayBuffer();
        return new Blob([buf], {type:"application/octet-stream"});
      }catch(err){
        log(`  （${name} 固化内存失败，改用流式 Blob）：${err.message}`);
        return b;
      }
    }

    setStatus("预解压 system 分区（大分区存 IndexedDB，可能较慢，请耐心）…");
    await idbClear();
    const sysBlobs = {};
    const sysChunks = {};
    const LIMIT = 1.5 * 1024 * 1024 * 1024;
    for(const name of SYSTEM_IMAGES){
      const en = findImg(inner.map, name);
      if(!en) continue;
      const usize = en.uncompressedSize || 0;
      if(usize && usize <= LIMIT){
        setStatus(`解压 ${name}…`);
        const b = await entryToBlob(en);
        const buf = await b.arrayBuffer();
        sysBlobs[name] = new Blob([buf], {type:"application/octet-stream"});
        log(`  预解压 ${name}（${(buf.byteLength/1e6).toFixed(0)} MB，内存固化）`);
      } else {
        setStatus(`流式解压大分区 ${name}（${(usize/1e9).toFixed(2)}GB）分块存 IndexedDB，较慢请耐心…`);
        log(`  流式分块解压 ${name}（约 ${(usize/1e9).toFixed(2)} GB）…`);
        sysChunks[name] = await extractEntryToIdbChunks(en, "sys_" + name, (p)=>onProgress(name + "(解压)", p), log);
      }
    }

    let superBlobMem = null;
    const superE = findByExact(inner.map, "super_empty.img");
    if(superE){
      setStatus("解压 super_empty 到内存…");
      const sb = await entryToBlob(superE);
      try{
        superBlobMem = await sb.arrayBuffer();
        log(`  super 已入内存（${(superBlobMem.byteLength/1e6).toFixed(0)} MB）`);
      }catch(err){
        throw new Error("super 读入内存失败(可能单文件过大)：" + err.message);
      }
    }

    for(const name of BOOT_CRITICAL){
      const img = await getImg(name);
      if(img){
        log(`→ 刷入 ${name} …`);
        await device.flashBlob(name, img, (p)=>onProgress(name, p));
        log(`  ${name} 完成。`);
      }
    }

    try{
      log("擦除可能残留的自定义 AVB key…");
      await device.runCommand("erase:avb_custom_key");
    }catch(err){
      log("erase avb_custom_key 跳过：" + err.message);
    }
    let avb = findByPattern(outer.map, /avb_pkmd\.bin$/);
    if(avb){
      await flashOne(device, avb, "avb_custom_key", log, onProgress);
    }

    if(superBlobMem){
      log("准备刷 super：先切换到 fastbootd…");
      setStatus("正在切换到 fastbootd（关键步骤，设备会重启，请耐心等待/按提示操作）…");
      try{ await device.reboot("fastboot", false); }catch(_){}
      const ok = await waitForMode(device, true, log, setStatus, manualConnect);
      if(!ok) throw new Error("未能进入 fastbootd，无法刷 super");
      let superName = "super";
      try{
        const sn = await device.getVariable("super-partition-name");
        if(sn) superName = sn;
      }catch(_){}
      log(`上传 super 模板到 ${superName} …`);
      await device.upload(superName, superBlobMem, (p)=>onProgress("super", p));
      await device.runCommand(`update-super:${superName}${wipe ? ":wipe" : ""}`);
      log("super 更新完成。");

      for(const name of SYSTEM_IMAGES){
        if(sysBlobs[name]){
          log(`→ 刷入 ${name}（${(sysBlobs[name].size/1e6).toFixed(0)} MB）…`);
          await device.flashBlob(name, sysBlobs[name], (p)=>onProgress(name, p));
          log(`  ${name} 完成。`);
        } else if(sysChunks[name]){
          const info = sysChunks[name];
          if(info.size % 4096 !== 0){
            throw new Error(`${name} 大小 ${info.size} 不是 4096 的整数倍，分段刷需要对齐，已停止。`);
          }
          log(`→ 分段刷入大分区 ${name}（${(info.size/1e9).toFixed(2)} GB）…`);
          await flashRawChunked(device, name, info, 4096, log, setStatus, onProgress);
          await idbDelChunks(info);
        }
      }
      log("切回 bootloader…");
      try{ await device.reboot("bootloader", false); }catch(_){}
      await waitForMode(device, false, log, setStatus, manualConnect);
    } else {
      log("（无 super_empty.img，跳过 super 步骤）");
    }

    if(wipe){
      log("擦除 userdata…");
      try{ await device.runCommand("erase:userdata"); }catch(err){ log("erase userdata：" + err.message); }
    }

    log("✅ 全部分区刷写完成。");
  } finally {
    await idbClear();
    try{ if(inner && inner.reader) await inner.reader.close(); }catch(_){}
    try{ if(outer && outer.reader) await outer.reader.close(); }catch(_){}
  }
}

window.FlashEngine = { flashFactoryManual };
