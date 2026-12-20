// Registers the service worker and shows an "Install app" button when the browser allows it.
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js");
let deferred = null;
const btn = document.createElement("button");
btn.textContent = "Install app"; btn.hidden = true;
btn.style.cssText = "position:fixed;right:14px;bottom:14px;z-index:9;box-shadow:0 2px 8px rgba(0,0,0,.25)";
addEventListener("beforeinstallprompt", e => { e.preventDefault(); deferred = e; btn.hidden = false; });
btn.onclick = async () => { if (!deferred) return; deferred.prompt(); await deferred.userChoice; deferred = null; btn.hidden = true; };
addEventListener("appinstalled", () => btn.hidden = true);
document.addEventListener("DOMContentLoaded", () => document.body.appendChild(btn));
