# Dokumentacja techniczna projektu inżynierskiego

Dokumentacja techniczna projektu inżynierskiego opisuje architekturę, zasady Build Once, OCI, OIDC, ECS i procedury operatorskie. Zawiera również szczegółowe informacje dotyczące konfiguracji Terraform, pipeline CI/CD oraz testów aplikacji kontenerowej w AWS.

## Spis treści

- [Projekt i wymagania wstępne](#projekt-i-wymagania-wstępne)
- [Architektura aplikacji i AWS](#architektura-aplikacji-i-aws)
- [Terraform i podział odpowiedzialności](#terraform-i-podział-odpowiedzialności)
- [CI/CD i Build Once](#cicd-i-build-once)
- [Archiwum OCI i atestacja](#archiwum-oci-i-atestacja)
- [OIDC i weryfikacja wdrożenia](#oidc-i-weryfikacja-wdrożenia)
- [Procedury operatorskie](#procedury-operatorskie)

## Projekt i wymagania wstępne

Aplikacja była tworzona w języku Python 3.12, FastAPI, Pydantic v2 i Uvicorn. Wszelkie zależności zostały określone w pliku [`pyproject.toml`](../pyproject.toml) i zablokowane w [uv.lock](../uv.lock).

Do lokalnej pracy z projektem wymagane są:
- Python w wersji 3.12
- [uv](https://docs.astral.sh/uv/) - narzędzie do zarządzania środowiskiem wirtualnym i uruchamiania aplikacji
- [Docker](https://www.docker.com/) - platforma do uruchamiania kontenerów

Do pracy z infrastrukturą AWS wymagane są:
- [Terraform](https://developer.hashicorp.com/terraform) - narzędzie do definiowania infrastruktury jako kodu
- [AWS CLI v2](https://aws.amazon.com/cli/) - interfejs do zarządzania usługami AWS
- autoryzowana sesja AWS SSO z odpowiednimi uprawnieniami do tworzenia i zarządzania zasobami

Lokalne uruchomienie aplikacji i testów nie wymaga dostępu do AWS:

```bash
uv sync --locked
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Kontrola lokalna testów obejmuje `GET /health`, `GET /version` i testy `uv run pytest`, `uv run ruff check .` oraz `uv run ruff format --check .`.

Zmienne środowiskowe `APP_ENV`, `GIT_SHA` i `LOG_LEVEL` konfigurowane są w pliku [`app/config.py`](../app/config.py). Podczas wdrożenia zmienna `GIT_SHA` odpowiada pełnemu SHA commita źródłowego.

## Architektura aplikacji i AWS

### Aplikacja i kontener

[`app/main.py`](../app/main.py) tworzy aplikację FastAPI, która dołącza trasy z [`app/routes.py`](../app/routes.py). Schematy żądań i odpowiedzi definiowane są w [`app/models.py`](../app/models.py), a demonstracyjne zadania w [`app/store.py`](../app/store.py).

Dostępne są endpointy:
- `GET /` - strona główna
- `GET /health` - sprawdzenie stanu aplikacji
- `GET /version` - wyświetlenie wersji aplikacji
- `GET /tasks` - lista zadań
- `GET /tasks/{task_id}` - pobranie zadania po jego ID
- `POST /tasks` - utworzenie nowego zadania
- `GET /docs` - dokumentacja OpenAPI i Swagger UI

Zadania są przechowywane tylko w pamięci procesu, więc restart lub wymiana zadania ECS spowoduje ich trwałe usunięcie.

[`app/logging.py`](../app/logging.py) konfiguruje logowanie w formacie JSON, które jest kompatybilne z CloudWatch. Jeden rekord logu zawiera czas UTC, poziom logu, metodę, ścieżkę bez query string, status, czas obsługi i pełny Git SHA z repozytorium.

Na podstawie [`Dockerfile`](../Dockerfile) budowany jest obraz kontenera `linux/amd64`. Aplikacja działa na porcie 8000 jako użytkownik bez uprawnień roota.

### Sieć i usługi

VPC `10.20.0.0/16` zawiera dwie publiczne podsieci w różnych strefach dostępności, Internet Gateway oraz trasę domyślną. Publiczny ALB przyjmuje ruch HTTP na porcie 80 z adresów IPv4 /32 skonfigurowanych w zmiennej `alb_allowed_cidrs`, która jest zadeklarowana w pliku [`terraform/environments/dev/base/variables.tf`](../terraform/environments/dev/base/variables.tf), a jej wartość jest przypisywana w lokalnym, nieśledzonym przez Git pliku `terraform/environments/dev/base/local.auto.tfvars`, przykładowo:

```hcl
alb_allowed_cidrs = ["<ADRES_IP>/32"]
```

Target group typu `ip` kieruje ruch na port 8000 i sprawdza endpoint `/health`. Podczas automatycznej weryfikacji osobna grupa bezpieczeństwa czasowo dopuszcza adres runnera GitHub Actions. Grupa bezpieczeństwa zadania ECS przyjmuje ruch na porcie 8000 tylko z grupy ALB. Środowisko nie używa NAT Gateway.

ECS Fargate uruchamia jedno zadanie Linux x86_64 w trybie `awsvpc` z 256 jednostkami CPU i 512 MiB pamięci RAM. ECR przechowuje obrazy z niezmiennymi tagami SHA. CloudWatch Logs odbiera logi kontenera z retencją ustawioną na 7 dni.

Przykładowy przebieg ruchu:

```mermaid
flowchart TD
    Operator["Operator z dozwolonego adresu IP"] --> ALB["ALB - HTTP/80"]
    Runner["Runner GitHub Actions"] -->|Tymczasowa reguła dostępu| ALB
    ALB --> TG["Grupa docelowa - port 8000"]
    TG --> ECS["ECS Fargate - FastAPI"]
    ECR["Amazon ECR"] -->|Obraz kontenera| ECS
    ECS -->|Logi aplikacji| CW["CloudWatch Logs"]
```

Konfiguracja źródłowa zawarta jest w [`terraform/environments/dev/base/`](../terraform/environments/dev/base/) i [`terraform/environments/dev/application/`](../terraform/environments/dev/application/).

## Terraform i podział odpowiedzialności

| Root module | Zakres | Stan |
| --- | --- | --- |
| [`bootstrap`](../terraform/bootstrap/) | Bucket S3 dla stanu, wersjonowanie, szyfrowanie, blokada dostępu publicznego i wymuszenie TLS | Lokalny stan z zabezpieczoną kopią poza Git |
| [`base`](../terraform/environments/dev/base/) | VPC, sieć, SG, ECR, klaster ECS, IAM/OIDC, CloudWatch, Lambda i Scheduler | Osobny klucz S3 `dev/base.tfstate` |
| [`application`](../terraform/environments/dev/application/) | ALB, listener, target group, wzorcowa Task Definition, ECS Service i parametr SSM | Osobny klucz S3 `dev/application.tfstate` |

Stan zdalny używa szyfrowania i `use_lockfile=true`. Nazwa bucketu przekazywana jest podczas inicjalizacji backendu i nie jest przechowywana w samym repozytorium. Moduł application czyta outputy z modułu base.

Terraform tworzy początkowy ECS Task Definition i zapisuje ARN w parametrze SSM, a pipeline CD korzysta dokładnie z tego wzorca, zmienia obraz i `GIT_SHA`, rejestruje nową rewizję oraz aktualizuje usługę ECS. Podczas zwykłej aktualizacji istniejącej już usługi ustawienie `ignore_changes = [task_definition]` chroni przed cofnięciem wersji wdrożonej przez CD, ale nie wykrywa wszystkich zmian faktycznie używanego Task Definition. Dodatkowo usługa ma `prevent_destroy=true`, a wzorcowy Task Definition ma `skip_destroy=true` i `track_latest=false`.

Samo polecenie `terraform plan` z wynikiem `No changes` nie potwierdza jaki obraz działa w ECS. W tym celu służy osobny skrypt [`audit-deployment-drift.py`](../scripts/audit-deployment-drift.py), który porównuje SSM, usługę, działające zadania, SHA i digest obrazu. Przy planowaniu istniejącego modułu application trzeba podać SHA i digest obrazu wzorcowego Task Definition z SSM. Podanie danych aktualnej wersji CD może pokazać zmianę, której w rzeczywistym środowisku nie ma.

## CI/CD i Build Once

Jeden [workflow GitHub Actions](../.github/workflows/ci-cd.yml) działa dla pull requestów i pushów do gałęzi `main`. Zadanie `application-ci` uruchamia Pytest i Ruff, sprawdza Dockerfile, buduje obraz `linux/amd64` oraz testuje uruchomiony kontener, natomiast zadanie `terraform-ci` sprawdza format i poprawność wszystkich trzech modułów Terraform bez dostępu do AWS. Pull request nie wdraża aplikacji.

Przy pushu do gałęzi `main` CI buduje obraz tylko raz i zapisuje go jako archiwum OCI `image.oci.tar` wraz z sumą SHA-256. Kontener testowany w CI jest importowany z tego właśnie archiwum. Po sukcesie obu zadań CI job `deploy` może pobrać artefakt z tego samego przebiegu, gdy czasowo ustawiono `CD_ENABLED=true`. Obraz nie jest budowany ponownie. Brak artefaktu zatrzymuje wdrożenie albo wymaga jawnego ponowienia całego workflowu. Artefakt jest przechowywany przez jeden dzień, a równoległe wdrożenia są kolejkowane bez anulowania już rozpoczętego.

## Archiwum OCI i atestacja

Archiwum OCI zawiera indeks obrazu, manifest dla `linux/amd64`, warstwy oraz powiązany manifest atestacji utworzony przez BuildKit. CI sprawdza sumę archiwum, digesty elementów, ich powiązania i etykietę `org.opencontainers.image.revision` z pełnym Git SHA. Przed wdrożeniem te kontrole powtarza [`oci_artifact.py`](../scripts/oci_artifact.py), dzięki czemu do ECR trafia ten sam artefakt, który został sprawdzony i użyty do testu kontenera.

[`deploy.py`](../scripts/deploy.py) publikuje archiwum do ECR poprzez Skopeo, zachowując przy tym digesty, a następnie sprawdza obecność indeksu, manifestu platformy i atestacji w rejestrze. Obraz otrzymuje niezmienny tag, który odpowiada pełnemu SHA. Jeśli dany tag już istnieje, wymagana jest zgodność digestu i całego grafu OCI - inny obraz nie jest publikowany pod tym samym tagiem. ECS Task Definition wskazuje obraz po digescie indeksu. Kontrola działającego zadania uwzględnia to, że ECS może podać digest indeksu albo manifestu platformy.

## OIDC i weryfikacja wdrożenia

Dostęp do AWS w jobie `deploy` odbywa się przez GitHub OIDC bez kluczy w repozytorium. Ten job jest jedynym, który otrzymuje uprawnienie `id-token: write`. Rola AWS jest ograniczona do zatwierdzonego repozytorium, gałęzi `main` i potrzebnych operacji ECR, ECS, SSM oraz tymczasowej grupy bezpieczeństwa. Konfiguracja znajduje się w [`github-oidc.tf`](../terraform/environments/dev/base/github-oidc.tf) i [`github-cd-iam.tf`](../terraform/environments/dev/base/github-cd-iam.tf). CD nie zarządza stanem Terraform ani główną allowlistą ALB.

Przed zmianą usługi skrypt sprawdza aktualny SHA `main`, stan aplikacji i zgodność poprzedniego wdrożenia, a następnie publikuje obraz, rejestruje nowy Task Definition na podstawie wzorca SSM i aktualizuje ECS Service. Weryfikacja czeka na zakończenie wdrożenia, jedno działające zadanie właściwej wersji i zdrowy target ALB. Dopiero na sam koniec sprawdza odpowiedzi HTTP 200 z `/health` i `/version` oraz pełny SHA nowej wersji.

Na czas testu HTTP runner otrzymuje regułę TCP/80 dla swojego publicznego adresu IPv4 `/32` w osobnej grupie bezpieczeństwa. Pipeline próbuje ją usunąć po teście, także przy wystąpieniu błędu.

## Procedury operatorskie

### Pierwsze uruchomienie środowiska

1. Zweryfikuj region `eu-north-1`, uprawnienia AWS, sesję SSO, stan Git oraz brak aktualnie prowadzonych wdrożeń. Każdy plan i `apply` wymaga zgody odpowiedniej do operacji.
2. Następnie utwórz moduł `bootstrap` po wstępnym przeglądzie planu. Jego lokalny stan powinien być zabezpieczony poza repozytorium Git. Po tym zainicjuj moduł `base` z nazwą bucketu S3 i wykonaj plan.
3. Zbuduj i opublikuj pierwszy obraz z tagiem pełnego Git SHA. Digest indeksu OCI i manifestu platformy powinny być zachowane w bezpiecznym miejscu.
4. Zainicjuj moduł `application` z osobnym stanem. Uzupełnij parametry `state_bucket_name`, `bootstrap_git_sha` oraz `bootstrap_image_digest` wybranego obrazu. Po zatwierdzeniu `apply` zweryfikuj nowy DNS ALB, allowlistę, SSM, ECS, zdrowie targetu, endpointy `/health`, `/version` oraz logi dostępne w CloudWatch.

### Kontrola driftu i zgodności

Do przeprowadzenia kontroli driftu i zgodności służą przygotowane skrypty:
- [`audit-deployment-drift.py`](../scripts/audit-deployment-drift.py) - wykrywa rozbieżności działającej wersji
- [`audit-ecr-images.py`](../scripts/audit-ecr-images.py) - sprawdza obrazy i ich powiązania w ECR

### Usunięcie i odtworzenie modułu application

Skrypty [`destroy-application.py`](../scripts/destroy-application.py) i [`recreate-application.py`](../scripts/recreate-application.py) przygotowują zapisane plany dla modułu application. Przed usunięciem należy wyłączyć CD, poczekać na pustą kolejkę, zabezpieczyć stan i dowody oraz zapisać zweryfikowany obraz do późniejszego odtworzenia. Skrypt służący do usuwania stosuje tymczasowy plik override dla ochrony `prevent_destroy`.

Wykonanie `apply` wymaga osobnego zatwierdzenia konkretnego planu i jego SHA-256. Po usunięciu konieczne jest sprawdzenie braku usługi, ALB i zadań application oraz zachowanie modułów `base`, `bootstrap`, stanów i obrazów ECR. Do odtworzenia wymagany jest nowy plan i osobna zgoda. Po nim ponownie trzeba sprawdzić DNS ALB, allowlistę, SSM, ECS, HTTP, logi oraz uprawnienia CD. Wszelkie utworzone zadania, które były przechowywane w pamięci aplikacji zostaną utracone.
