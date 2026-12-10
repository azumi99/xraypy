/* global firebase */
const workerConfig = Object.fromEntries(new URL(self.location.href).searchParams);
const keys = ["apiKey", "projectId", "messagingSenderId", "appId"];

self.addEventListener("notificationclick", (event) => {
  const path = event.notification.data?.path;
  if (!/^\/(cas|bgd)\/awb\/rescan\/\d+$/.test(path || "")) return;
  event.notification.close();
  event.waitUntil(self.clients.openWindow(path));
});

if (keys.every((key) => workerConfig[key])) {
  importScripts("__FIREBASE_SDK_URL__/firebase-app-compat.js", "__FIREBASE_SDK_URL__/firebase-messaging-compat.js");
  firebase.initializeApp(Object.fromEntries(keys.map((key) => [key, workerConfig[key]])));
  firebase.messaging().onBackgroundMessage(({ data }) => {
    if (data?.kind !== "awb.rescan_requested") return;
    return self.registration.showNotification("Xray Cargo", {
      body: data.body || "Ada pengajuan rescan X-ray baru.",
      tag: `rescan-${data.notification_id}`,
      data: { path: `/${data.warehouse}/awb/rescan/${data.awb_id}` },
    });
  });
}
