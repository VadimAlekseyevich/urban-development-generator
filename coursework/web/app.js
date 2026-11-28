const health = document.querySelector("#health");

try {
  const response = await fetch("/api/health");
  if (!response.ok || (await response.json()).status !== "ok") {
    throw new Error("Health check failed");
  }
  health.textContent = "Сервис доступен.";
} catch {
  health.textContent = "Сервис недоступен.";
}
