// API reference for admins, served by app/api_docs.py. Everything loads from this server.
Scalar.createApiReference("#app", {
  url: "/openapi.json",
  // Requests go straight to this server with the admin's session; app/main.py limits them to
  // reading, plus the account, WhatsApp and login APIs.
  servers: [{ url: window.location.origin }],
  hideClientButton: true,
  withDefaultFonts: false,
  telemetry: false,
  agent: { disabled: true },
  mcp: { disabled: true },
  showDeveloperTools: "never",
});
