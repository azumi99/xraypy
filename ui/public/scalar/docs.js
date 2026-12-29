// API reference for admins, served by app/api_docs.py. Everything loads from this server.
Scalar.createApiReference("#app", {
  url: "/openapi.json",
  hideTestRequestButton: true, // reading only: requests here would run against live data
  hideClientButton: true,
  withDefaultFonts: false,
  telemetry: false,
  agent: { disabled: true },
  mcp: { disabled: true },
  showDeveloperTools: "never",
});
