"""Bounded REST adapter for Garant Connect v2. No response/credential logging."""
import httpx


class GarantError(RuntimeError):
    pass


class GarantClient:
    def __init__(self, token):
        self.token = token

    async def request(self, method, path, **kwargs):
        try:
            async with httpx.AsyncClient(base_url="https://api.garant.ru/v2/", timeout=25,
                    headers={"Authorization": f"Bearer {self.token}", "Accept": "application/json",
                             "Content-Type": "application/json"}) as client:
                response = await client.request(method, path, **kwargs)
                response.raise_for_status()
                return response.json()
        except httpx.HTTPStatusError as exc:
            raise GarantError(f"Гарант: HTTP {exc.response.status_code}; проверьте токен, доступ и лимиты") from None
        except (httpx.HTTPError, ValueError):
            raise GarantError("Гарант: ошибка соединения или формата ответа") from None

    async def search(self, text):
        return await self.request("POST", "search", json={"text": text, "env": "internet", "sort": 0, "sortOrder": 0, "page": 1})

    async def info(self, topic):
        return await self.request("GET", f"topic/{topic}")

    async def redactions(self, topic):
        return await self.request("GET", f"redactions/{topic}")

    async def snippets(self, topic, text):
        return await self.request("POST", "snippets", json={"topic": topic, "text": text})

    async def block(self, topic, entry):
        return await self.request("GET", f"topic/{topic}/entry/{entry}/html")

    async def limits(self):
        return await self.request("GET", "limits")
