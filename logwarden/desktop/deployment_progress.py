from logwarden.deployment.diagnostics import DiagnosticIssue, ServerDiagnostics
from logwarden.deployment.docker_install import DockerAction, DockerRequest
from logwarden.deployment.state import STEPS, DeploymentState, DeploymentStatus, DeploymentStep, FailureCode
from logwarden.users.enums import AdminBootstrapStatus

STAGES = {
    DeploymentStep.CONNECT: "Подключение по SSH",
    DeploymentStep.DIAGNOSTICS: "Проверка сервера",
    DeploymentStep.PREPARE_DOCKER: "Подготовка Docker",
    DeploymentStep.CONFIGURE: "Настройка окружения",
    DeploymentStep.UPLOAD: "Передача файлов",
    DeploymentStep.START_SERVICES: "Запуск сервисов",
    DeploymentStep.BOOTSTRAP: "Администратор",
    DeploymentStep.VERIFY: "Проверка API",
}

ACTIVITY = {
    DeploymentStep.CONNECT: "Проверяем ключ сервера и подключаемся по SSH.",
    DeploymentStep.DIAGNOSTICS: "Проверяем систему, доступ к каталогам, ресурсы и свободные порты.",
    DeploymentStep.PREPARE_DOCKER: "Собираем архив и проверяем Docker Engine и Compose.",
    DeploymentStep.CONFIGURE: "Проверяем каталог установки и настройки сервера.",
    DeploymentStep.UPLOAD: "Загружаем архив по SFTP и проверяем контрольную сумму.",
    DeploymentStep.START_SERVICES: "Собираем образы, выполняем миграции и ждём готовности контейнеров.",
    DeploymentStep.BOOTSTRAP: "Проверяем наличие активного администратора.",
    DeploymentStep.VERIFY: "Проверяем /health и /ready через SSH-туннель.",
}

ERRORS = {
    FailureCode.CONNECTION: "Нет связи по SSH. Проверьте адрес сервера, порт и соединение.",
    FailureCode.TUNNEL_FAILED: "Не удалось открыть туннель. Проверьте доступность API и разрешение SSH на проброс порта.",
    FailureCode.HOST_KEY: "Не удалось проверить ключ сервера. Сверьте его отпечаток и проверьте ~/.ssh/known_hosts.",
    FailureCode.HOST_KEY_CHANGED: "Ключ сервера изменился. Уточните новый отпечаток у администратора.",
    FailureCode.CREDENTIAL_STORE: "Откройте системное хранилище учётных данных и повторите попытку.",
    FailureCode.AUTHENTICATION: "Проверьте имя SSH-пользователя, приватный ключ и парольную фразу.",
    FailureCode.TIMEOUT: "Время ожидания истекло. Проверьте связь и состояние процессов на сервере.",
    FailureCode.UNSUPPORTED_SERVER: "Проверьте версию Linux и архитектуру процессора.",
    FailureCode.PERMISSION_DENIED: "Проверьте права SSH-пользователя на каталоги и выполнение нужных команд.",
    FailureCode.COMMAND_FAILED: "Сервер не смог выполнить команду. Проверьте системные утилиты и права доступа.",
    FailureCode.BUNDLE_INVALID: "Не удалось собрать архив. Проверьте локальные исходники и версию проекта.",
    FailureCode.CHECKSUM_MISMATCH: "Контрольные суммы не совпали. Проверьте исходники и повторите передачу.",
    FailureCode.RELEASE_CONFLICT: "Файлы релиза отличаются от ожидаемых. Проверьте каталог releases на сервере.",
    FailureCode.TRANSFER_FAILED: "Не удалось передать файлы. Проверьте SFTP и свободное место.",
    FailureCode.NOT_READY: "API не подтвердил готовность. Проверьте контейнеры, базу данных и порт API.",
    FailureCode.DOCKER_CONFIRMATION_REQUIRED: "Для изменения настроек Docker требуется подтверждение.",
    FailureCode.DOCKER_UNAVAILABLE: "Проверьте запуск Docker Engine и доступ к его сокету.",
    FailureCode.DOCKER_INCOMPATIBLE: "Проверьте версии Docker CLI, Engine и Compose и совместимость пакетов.",
    FailureCode.DOCKER_INSTALL_FAILED: "Проверьте доступ к репозиторию Docker и состояние пакетов APT.",
    FailureCode.CONFIGURATION_CONFLICT: "Настройки сервера отличаются от плана. Проверьте .env и выбранные порты.",
    FailureCode.COMPOSE_INVALID: "Проверьте конфигурацию Docker Compose установленного релиза.",
    FailureCode.SERVICE_START_FAILED: "Проверьте журналы контейнеров и результат миграций.",
    FailureCode.ADMIN_BOOTSTRAP_FAILED: "Проверьте доступность базы и состояние первой учётной записи.",
    FailureCode.ADMIN_RECOVERY_REQUIRED: "Нет активного администратора. Восстановите доступ через create-admin на сервере.",
    FailureCode.INSTALLATION_MISMATCH: "Не удалось подтвердить установку. Проверьте каталог, порты и контейнеры проекта.",
    FailureCode.VERSION_UNSUPPORTED: "Нужны версии из трёх чисел, например 1.2.0.",
    FailureCode.DOWNGRADE_BLOCKED: "Версия на сервере новее локальной. Понижение версии заблокировано.",
    FailureCode.UPDATE_BUSY: "Для этого каталога уже выполняется обновление. Дождитесь его завершения.",
    FailureCode.UPDATE_BUILD_FAILED: "Новые образы не собраны. Работающие сервисы не остановлены.",
    FailureCode.UPDATE_MIGRATION_FAILED: "Ошибка миграций. Приложение остановлено. Проверьте журнал migrations и базу перед восстановлением.",
    FailureCode.INVALID_ADMIN_INPUT: "Проверьте имя и пароль первого администратора.",
}

ISSUES = {
    DiagnosticIssue.UNSUPPORTED_OS: "Нужна поддерживаемая версия Ubuntu или Debian.",
    DiagnosticIssue.UNSUPPORTED_ARCHITECTURE: "Нужен процессор x86_64 или aarch64.",
    DiagnosticIssue.INSTALL_NOT_WRITABLE: "Выберите доступный для записи каталог установки.",
    DiagnosticIssue.LOGS_NOT_READABLE: "Проверьте права чтения каталога логов.",
    DiagnosticIssue.UNSAFE_PATH: "Проверьте расположение каталогов установки и логов.",
    DiagnosticIssue.PORT_IN_USE: "Освободите занятые порты",
    DiagnosticIssue.DISK_FULL: "На диске нет свободного места.",
    DiagnosticIssue.LOW_MEMORY: "Оперативной памяти меньше рекомендованного объёма.",
    DiagnosticIssue.LOW_DISK: "Свободного места меньше рекомендованного объёма.",
}

CANCEL_NOTE = "Изменения на сервере сохранятся. Запущенные команды могут продолжить работу."


def completed_steps(state: DeploymentState) -> int:
    if state.status == DeploymentStatus.SUCCEEDED:
        return len(STEPS)
    return STEPS.index(state.step) if state.step else 0


def diagnostics_text(report: ServerDiagnostics) -> str:
    lines = [
        f"{report.distribution} {report.version} · {report.architecture}",
        f"Память {report.memory_bytes / 1024**3:.1f} ГиБ · свободно на диске {report.disk_free_bytes / 1024**3:.1f} ГиБ",
    ]
    for issue in (*report.blockers, *report.warnings):
        text = ISSUES[issue]
        if issue == DiagnosticIssue.PORT_IN_USE:
            text += " " + ", ".join(map(str, report.busy_ports)) + "."
        lines.append(text)
    if report.installed:
        lines[:0] = [
            f"LogWarden {report.installed.version} → {report.plan.version}",
            f"Каталог · {report.install_dir}",
            "API и воркеры будут остановлены на время миграций. Сделайте резервную копию базы заранее.",
            "Автоматического отката нет. PostgreSQL и Redis продолжат работу.",
        ]
    elif not report.blockers:
        lines.extend((
            f"Установить LogWarden {report.plan.version} в {report.install_dir}?",
            "Будут подготовлены настройки, загружены файлы и запущены контейнеры с миграциями.",
            "Отмена не откатывает изменения на сервере.",
        ))
    return "\n".join(lines)


def describe(state: DeploymentState) -> str:
    if state.status == DeploymentStatus.UP_TO_DATE:
        return f"На сервере уже установлена версия {state.plan.version}. Изменений нет."
    if state.status == DeploymentStatus.FAILED:
        if state.diagnostics and state.diagnostics.blockers:
            return diagnostics_text(state.diagnostics)
        if state.failure == FailureCode.NOT_READY and state.step == DeploymentStep.START_SERVICES:
            return "Проверьте состояние контейнеров и код завершения миграций в Docker Compose."
        return ERRORS[state.failure]
    if state.status == DeploymentStatus.CANCELLED:
        return CANCEL_NOTE if state.step in STEPS[2:] else "Операция отменена до изменения сервера."
    if state.status == DeploymentStatus.SUCCEEDED:
        if state.plan.update_existing:
            return (
                f"Версия {state.diagnostics.installed.version} → {state.release.version}. "
                "Миграции завершены, сервисы готовы. API проверен через SSH."
            )
        admin = "Создан первый администратор." if state.admin == AdminBootstrapStatus.CREATED else "Администратор уже есть."
        return f"{admin}\nСервисы запущены. Через SSH-туннель проверены API и его подключение к базе.\nПроверочный туннель закрыт."
    if state.status == DeploymentStatus.AWAITING_CONFIRMATION:
        return diagnostics_text(state.diagnostics)
    if state.status == DeploymentStatus.AWAITING_ADMIN:
        return "Для продолжения нужны данные первого администратора."
    if state.plan.update_existing and state.step:
        return {
            DeploymentStep.DIAGNOSTICS: "Определяем версию по работающему контейнеру и проверяем установку.",
            DeploymentStep.CONFIGURE: "Проверяем существующую конфигурацию без изменения .env.",
            DeploymentStep.START_SERVICES: "Собираем образы, выполняем миграции и перезапускаем API и воркеры.",
            DeploymentStep.BOOTSTRAP: "Проверяем наличие действующего администратора.",
        }.get(state.step, ACTIVITY[state.step])
    return ACTIVITY[state.step] if state.step else "Подготовка к подключению."


def docker_text(request: DockerRequest) -> str:
    lines = [{
        DockerAction.INSTALL_ENGINE: "Установить Docker Engine и запустить службу?",
        DockerAction.INSTALL_COMPOSE: "Установить Docker Compose?",
        DockerAction.USE_SUDO: "Разрешить выполнение команд Docker через sudo?",
    }[request.action]]
    if request.configure_repository:
        lines.append("При необходимости будет добавлен репозиторий Docker.")
    if request.packages:
        lines.append("Пакеты · " + ", ".join((*request.prerequisites, *request.packages)))
        if request.use_sudo:
            lines.append("Установка потребует sudo.")
    return "\n".join(lines)
