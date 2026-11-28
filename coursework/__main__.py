import uvicorn


def main() -> None:
    """Запустить локальный HTTP-сервис без внешней инфраструктуры."""
    uvicorn.run("coursework.app:app", host="127.0.0.1", port=8000)


if __name__ == "__main__":
    main()
