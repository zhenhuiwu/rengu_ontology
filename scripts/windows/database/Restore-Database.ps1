[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [ValidatePattern('^[A-Za-z0-9:.%-]+$')]
    [string]$DatabaseHost,
    [ValidateRange(1, 65535)]
    [int]$Port = 5432,
    [Parameter(Mandatory)]
    [ValidatePattern('^[A-Za-z0-9_][A-Za-z0-9_.-]{0,62}$')]
    [string]$DatabaseName,
    [ValidatePattern('^[A-Za-z0-9_][A-Za-z0-9_.-]{0,62}$')]
    [string]$AdminRole = 'postgres',
    [string]$PgBin
)

$ErrorActionPreference = 'Stop'
$dump = Join-Path $PSScriptRoot 'rengu_ontology.dump'
$metadata = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'backup-info.json') -Raw | ConvertFrom-Json
if ((Get-Item -LiteralPath $dump).Length -ne $metadata.bytes -or
    (Get-FileHash -LiteralPath $dump -Algorithm SHA256).Hash -ne $metadata.sha256) {
    throw 'Backup integrity check failed.'
}

if ($PgBin) {
    $psql = (Get-Item -LiteralPath (Join-Path $PgBin 'psql.exe')).FullName
    $restore = (Get-Item -LiteralPath (Join-Path $PgBin 'pg_restore.exe')).FullName
} else {
    $psql = (Get-Command psql.exe -CommandType Application).Source
    $restore = (Get-Command pg_restore.exe -CommandType Application).Source
}

& $restore --list $dump | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Use a pg_restore version compatible with this backup.' }

$connection = @('--host', $DatabaseHost, '--port', [string]$Port, '--username', $AdminRole, '--dbname', $DatabaseName, '--no-password')
function Invoke-DatabaseAdmin {
    & $psql -X -v ON_ERROR_STOP=1 @connection @args
    if ($LASTEXITCODE -ne 0) { throw 'A PostgreSQL command failed. Review the preceding error.' }
}

Write-Host "Restore target: $DatabaseHost port $Port database $DatabaseName"
$originalEnvironment = @{}
foreach ($name in 'PGPASSWORD', 'PGHOSTADDR', 'PGSERVICE') {
    $originalEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}
$password = Read-Host -AsSecureString 'Database admin password (Enter to use the existing libpq credentials)'
try {
    # libpq treats an empty PGSERVICE as a service name, so remove the variables.
    Remove-Item -LiteralPath Env:PGHOSTADDR, Env:PGSERVICE -ErrorAction SilentlyContinue
    if ($password.Length) {
        $buffer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($password)
        try { $env:PGPASSWORD = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($buffer) }
        finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($buffer) }
    }

    $targetMajor = Invoke-DatabaseAdmin -Atq -c "SELECT current_setting('server_version_num')::int / 10000"
    if ([int]$targetMajor -lt [int]$metadata.sourcePostgreSQLMajor) {
        throw "The target PostgreSQL must be version $($metadata.sourcePostgreSQLMajor) or newer."
    }
    $hasRelations = Invoke-DatabaseAdmin -Atq -c @'
SELECT EXISTS (
    SELECT FROM pg_class c JOIN pg_namespace n ON c.relnamespace = n.oid
    WHERE n.nspname NOT IN ('pg_catalog','information_schema','pg_toast')
      AND n.nspname NOT LIKE 'pg_temp_%' AND c.relkind IN ('r','p','v','m','f')
);
'@
    if ($hasRelations -ne 'f') { throw 'The target database contains existing relations. Use an empty target database.' }

    Invoke-DatabaseAdmin --single-transaction -f (Join-Path $PSScriptRoot 'prepare-roles.sql')
    & $restore --no-owner --exit-on-error --single-transaction @connection $dump
    if ($LASTEXITCODE -ne 0) { throw 'Database restore failed. The import transaction was rolled back.' }

    $revision = Invoke-DatabaseAdmin -Atq -c 'SELECT version_num FROM public.alembic_version'
    if ($revision -ne $metadata.alembic) { throw 'The restored Alembic revision differs from the backup metadata.' }
    Invoke-DatabaseAdmin --single-transaction -v "target_host=$DatabaseHost" -v "target_port=$Port" -f (Join-Path $PSScriptRoot 'rebind-local.sql')

    foreach ($role in @('rengu_app', 'rengu_ontology_qa_da34cf5c')) {
        $login = Invoke-DatabaseAdmin -Atq -c "SELECT rolcanlogin FROM pg_roles WHERE rolname = '$role'"
        if ($login -eq 'f') {
            Write-Host "Choose the password for $role."
            Invoke-DatabaseAdmin -c "\password $role" -c "ALTER ROLE $role LOGIN"
        }
    }
    Write-Host "Database restored at Alembic revision $revision."
} finally {
    $password.Dispose()
    foreach ($name in $originalEnvironment.Keys) {
        $value = $originalEnvironment[$name]
        if ($null -eq $value) { Remove-Item -LiteralPath "Env:$name" -ErrorAction SilentlyContinue }
        else { [Environment]::SetEnvironmentVariable($name, $value, 'Process') }
    }
}
