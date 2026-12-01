# Projekt i implementacja zautomatyzowanego procesu wdrażania aplikacji kontenerowej w środowisku AWS z wykorzystaniem Infrastructure as Code i CI/CD

Projekt inżynierski przedstawia proces testowania, budowania i wdrażania aplikacji kontenerowej w środowisku AWS, wykorzystując do tego podejście Infrastructure as Code (IaC) z użyciem Terraform oraz Continuous Integration/Continuous Deployment (CI/CD) poprzez GitHub Actions.

Repozytorium zawiera kompletną aplikację, definicje infrastruktury, pipeline CI/CD, testy oraz narzędzia operatorskie. Implementacja obejmuje jedno środowisko demonstracyjne `dev` w regionie `eu-north-1`.

Repozytorium składa się z kompletnej aplikacji, definicji infrastruktury, pipeline CI/CD, testów oraz narzędzi operatorskich. Implementacja obejmuje środowisko demonstracyjne `dev`, które znajduje się w regionie `eu-north-1`.

## Spis treści

- [Co zawiera projekt](#co-zawiera-projekt)
- [Jak działa wdrożenie](#jak-działa-wdrożenie)
- [Uruchomienie lokalne](#uruchomienie-lokalne)
- [Organizacja repozytorium](#organizacja-repozytorium)
- [Dokumentacja](#dokumentacja)

## Co zawiera projekt

Aplikacja demonstracyjna została napisana w języku Python w wersji 3.12 i frameworku FastAPI. Udostępnia ona między innymi endpointy `/health`, `/version` oraz przykładowe API zadań. Walidacja danych realizowana jest poprzez bibliotekę Pydantic, natomiast kontrola jakości kodu wspierana jest przez Pytest, HTTPX i Ruff. Zadania są przechowywane w pamięci procesu. Docker uruchamia aplikację bez uprawnień roota w celu zwiększenia bezpieczeństwa.

Terraform definiuje sieć VPC, Application Load Balancer (ALB), Elastic Container Registry (ECR), ECS Fargate, CloudWatch, IAM oraz stan w S3. Konfiguracja została podzielona na moduły `bootstrap`, `base` i `application`. Ruch HTTP do ALB jest ograniczony do zatwierdzonych adresów IP.

## Jak działa wdrożenie

Workflow [GitHub Actions](.github/workflows/ci-cd.yml) uruchamia testy aplikacji oraz walidację konfiguracji Terraform. Dla push do gałęzi `main` budowany jest jeden obraz kontenera `linux/amd64`, który następnie eksportowany jest jako archiwum OCI. W celu sprawdzenia sumy kontrolnej archiwum, indeksu, manifestu platformy, powiązanego manifestu atestacji oraz etykiety pełnego Git SHA, CI przeprowadza odpowiednie weryfikacje, zaś kontener testowy jest uruchamiany z tego samego archiwum.

Po włączeniu bramki CD, job wdrożeniowy pobiera zweryfikowany artefakt z tego przebiegu, ponownie go sprawdza i publikuje do ECR bez przebudowy obrazu, zgodnie z zasadą Build Once. Dostęp do AWS uzyskiwany jest poprzez GitHub OIDC bez potrzeby przechowywania statycznych kluczy bezpośrednio w repozytorium kodu źródłowego. Następnie rejestrowana jest nowa definicja zadania ECS, aktualizowana jest usługa AWS Fargate, a także sprawdzana jest stabilizacja, zdrowie targetu ALB oraz odpowiedzi endpointów `/health` i `/version` z oczekiwanym SHA. Kontrola OCI potwierdza integralność i powiązanie atestacji z obrazem, natomiast nie jest weryfikacją podpisu kryptograficznego.

## Uruchomienie lokalne

Do uruchomienia aplikacji bez konieczności korzystania z AWS wymagane są:
- Python w wersji 3.12 lub nowszej
- [uv](https://docs.astral.sh/uv/) - narzędzie do zarządzania środowiskiem wirtualnym i uruchamiania aplikacji

Uruchomienie aplikacji lokalnie można przeprowadzić za pomocą poniższych poleceń:

```bash
uv sync --locked
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Po starcie aplikacji można sprawdzić dostępność endpointów:
- `http://127.0.0.1:8000/health`
- `http://127.0.0.1:8000/version`

Dokumentacja API jest dostępna pod adresem `http://127.0.0.1:8000/docs`.

Testy i kontrolę stylu kodu można uruchomić za pomocą poleceń:

```bash
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

Zależności są zapisane w `pyproject.toml` i `uv.lock`.

## Organizacja repozytorium

| Ścieżka | Zawartość |
| --- | --- |
| [`app/`](app/) | Kod źródłowy aplikacji FastAPI |
| [`tests/`](tests/) | Testy aplikacji i skryptów |
| [`terraform/`](terraform/) | Infrastruktura AWS i bootstrap stanu |
| [`.github/workflows/`](.github/workflows/) | Automatyzacja CI/CD |
| [`scripts/`](scripts/) | Narzędzia wdrożeniowe i audytowe |
| [`docs/`](docs/) | Dokumentacja techniczna |

## Dokumentacja

Kompleksowe informacje dotyczące architektury, zasad Build Once, OCI, OIDC, ECS i procedur operatorskich zostały opisane w [dokumentacji technicznej projektu](docs/technical-documentation.md). Metodyka oraz wyniki eksperymentu są opracowane w osobnym materiale badawczym. Niniejszy README stanowi jedynie krótkie wprowadzenie do projektu.
