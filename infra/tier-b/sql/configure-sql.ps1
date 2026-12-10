param(
    [Parameter(Mandatory)][string]$HostName,
    [Parameter(Mandatory)][string]$NetworkPrefix,
    [Parameter(Mandatory)][string]$PodPrefix,
    [Parameter(Mandatory)][string]$SqlAdminPassword,
    [Parameter(Mandatory)][string]$CertificatePfx,
    [Parameter(Mandatory)][string]$CertificatePassword,
    [Parameter(Mandatory)][string]$CaCertificate
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$script:Failed = $false
$script:TempFiles = [System.Collections.Generic.List[string]]::new()
$script:TempDirectory = $null
$script:AddedCaThumbprint = $null
$script:ExpectedCaThumbprint = $null
$script:CertificateThumbprint = $null

function Write-ConfigLine([string]$Line) {
    [Console]::Out.WriteLine($Line)
}

function Get-FailureDetail([System.Management.Automation.ErrorRecord]$Record) {
    # Only the script line, the exception type and the command name are printed; error messages
    # can repeat parameter values.
    $exception = $Record.Exception
    while ($exception -is [System.Management.Automation.MethodInvocationException] -and
        $exception.InnerException) {
        $exception = $exception.InnerException
    }
    $type = $exception.GetType().FullName -replace '[^A-Za-z0-9_.+]', ''
    if ($type.Length -gt 120) { $type = $type.Substring(0, 120) }
    if (-not $type) { $type = 'unknown' }
    $line = 0
    $command = ''
    if ($Record.InvocationInfo) {
        $line = [int]$Record.InvocationInfo.ScriptLineNumber
        if ($Record.InvocationInfo.MyCommand -and $Record.InvocationInfo.MyCommand.Name) {
            $command = [string]$Record.InvocationInfo.MyCommand.Name -replace '[^A-Za-z0-9_.-]', ''
        }
    }
    if ($command.Length -gt 80) { $command = $command.Substring(0, 80) }
    if (-not $command) { $command = '-' }
    return "line $line $type $command"
}

function Invoke-ConfigStep([string]$Name, [scriptblock]$Action) {
    try {
        $changed = [bool](& $Action)
        $state = if ($changed) { 'changed' } else { 'unchanged' }
        Write-ConfigLine "sql-config ${Name}: ${state}"
        return $changed
    }
    catch {
        $code = 1
        if ($_.Exception -is [System.Data.SqlClient.SqlException]) {
            $code = [int]$_.Exception.Number
        }
        elseif ($_.Exception.HResult -ne 0) {
            $code = [Math]::Abs([int]$_.Exception.HResult)
        }
        Write-ConfigLine "sql-config ${Name}: failed ${code} $(Get-FailureDetail $_)"
        $script:Failed = $true
        return $false
    }
}

function Get-SqlInstance {
    $instances = 'HKLM:\SOFTWARE\Microsoft\Microsoft SQL Server\Instance Names\SQL'
    $instanceId = (Get-ItemProperty -LiteralPath $instances).MSSQLSERVER
    $setup = "HKLM:\SOFTWARE\Microsoft\Microsoft SQL Server\$instanceId\Setup"
    $version = [string](Get-ItemPropertyValue -LiteralPath $setup -Name Version)
    if (-not $instanceId -or -not $version.StartsWith('17.', [StringComparison]::Ordinal)) {
        throw [System.InvalidOperationException]::new()
    }
    $binary = Join-Path (Get-ItemPropertyValue -LiteralPath $setup -Name SQLPath) 'Binn\sqlservr.exe'
    if (-not (Test-Path -LiteralPath $binary -PathType Leaf)) {
        throw [System.IO.FileNotFoundException]::new()
    }
    return [pscustomobject]@{
        Id = $instanceId
        Binary = $binary
        RegistryPath = "HKLM:\SOFTWARE\Microsoft\Microsoft SQL Server\$instanceId\MSSQLServer"
    }
}

function New-SqlConnection([string]$Server, [bool]$Encrypt, [bool]$TrustCertificate) {
    # The builder is a dictionary, so PowerShell assigns a property name such as DataSource as a
    # connection string keyword, which the builder refuses; the values use the keywords instead.
    $builder = [System.Data.SqlClient.SqlConnectionStringBuilder]::new()
    $builder['Data Source'] = $Server
    $builder['Initial Catalog'] = 'master'
    $builder['User ID'] = 'cpadmin'
    $builder['Password'] = $SqlAdminPassword
    $builder['Application Name'] = 'CP_SQL_CONFIG_BOOTSTRAP'
    $builder['Connect Timeout'] = 10
    $builder['Pooling'] = $false
    $builder['Encrypt'] = $Encrypt
    $builder['TrustServerCertificate'] = $TrustCertificate
    return [System.Data.SqlClient.SqlConnection]::new($builder.ConnectionString)
}

function New-WindowsSqlConnection([string]$Server) {
    return [System.Data.SqlClient.SqlConnection]::new(
        "Server=$Server;Integrated Security=SSPI;Initial Catalog=master;Connect Timeout=2;Encrypt=False;TrustServerCertificate=True;Application Name=CP_SQL_CONFIG_BOOTSTRAP;Pooling=False"
    )
}

function Test-SqlAdminLogin {
    $connection = New-SqlConnection 'localhost' $false $true
    try {
        $connection.Open()
        $command = $connection.CreateCommand()
        $command.CommandText = "SELECT IS_SRVROLEMEMBER(N'sysadmin')"
        try {
            return [int]$command.ExecuteScalar() -eq 1
        }
        finally {
            $command.Dispose()
        }
    }
    catch {
        return $false
    }
    finally {
        $connection.Dispose()
    }
}

function Wait-SqlService {
    $deadline = [DateTime]::UtcNow.AddMinutes(5)
    while ([DateTime]::UtcNow -lt $deadline) {
        $connection = New-SqlConnection 'localhost' $false $true
        try {
            $connection.Open()
            return
        }
        catch {
            if ($_.Exception -is [System.Data.SqlClient.SqlException] -and
                $_.Exception.Number -eq 18456) {
                return
            }
            Start-Sleep -Seconds 2
        }
        finally {
            $connection.Dispose()
        }
    }
    throw [System.TimeoutException]::new()
}

function Wait-SqlServiceStopped {
    $deadline = [DateTime]::UtcNow.AddSeconds(60)
    while ([DateTime]::UtcNow -lt $deadline) {
        if ((Get-Service -Name 'MSSQLSERVER').Status -eq 'Stopped') {
            return $true
        }
        Start-Sleep -Seconds 2
    }
    return (Get-Service -Name 'MSSQLSERVER').Status -eq 'Stopped'
}

function Get-RunningSqlDependents {
    return @(
        (Get-Service -Name 'MSSQLSERVER').DependentServices |
            Where-Object { $_.Status -eq 'Running' } |
            ForEach-Object { $_.Name }
    )
}

function Start-SqlDependents([string[]]$Names) {
    foreach ($name in $Names) {
        Start-Service -Name $name
    }
}

function Set-SqlLogin([object]$Instance) {
    # A missing LoginMode value counts as Windows authentication only.
    $loginMode = Get-ItemPropertyValue -LiteralPath $Instance.RegistryPath -Name LoginMode `
        -ErrorAction SilentlyContinue
    if ($loginMode -eq 2 -and (Test-SqlAdminLogin)) {
        return $false
    }
    $dependentServices = Get-RunningSqlDependents
    if ((Get-Service -Name 'MSSQLSERVER').Status -ne 'Stopped') {
        Stop-Service -Name 'MSSQLSERVER' -Force
    }
    $serviceStopped = $true
    $connection = $null
    try {
        & net.exe start MSSQLSERVER '/mCP_SQL_CONFIG_BOOTSTRAP' >$null 2>&1
        if ($LASTEXITCODE -ne 0) {
            throw [System.ComponentModel.Win32Exception]::new($LASTEXITCODE)
        }
        $deadline = [DateTime]::UtcNow.AddMinutes(5)
        while ([DateTime]::UtcNow -lt $deadline) {
            try {
                $connection = New-WindowsSqlConnection 'localhost'
                $connection.Open()
                break
            }
            catch {
                if ($connection) { $connection.Dispose() }
                $connection = $null
                Start-Sleep -Seconds 2
            }
        }
        if (-not $connection -or $connection.State -ne [System.Data.ConnectionState]::Open) {
            throw [System.TimeoutException]::new()
        }
        $command = $connection.CreateCommand()
        $command.CommandText = @"
DECLARE @quotedPassword nvarchar(258) = QUOTENAME(@password, '''');
DECLARE @statement nvarchar(max);
IF NOT EXISTS (SELECT 1 FROM sys.server_principals WHERE name = N'cpadmin')
    SET @statement = N'CREATE LOGIN [cpadmin] WITH PASSWORD = ' + @quotedPassword +
        N', CHECK_POLICY = ON;';
ELSE
    SET @statement = N'ALTER LOGIN [cpadmin] WITH PASSWORD = ' + @quotedPassword +
        N', CHECK_POLICY = ON;';
EXEC (@statement);
ALTER LOGIN [cpadmin] ENABLE;
IF IS_SRVROLEMEMBER(N'sysadmin', N'cpadmin') <> 1
    ALTER SERVER ROLE [sysadmin] ADD MEMBER [cpadmin];
"@
        $parameter = $command.Parameters.Add('@password', [System.Data.SqlDbType]::NVarChar, 128)
        $parameter.Value = $SqlAdminPassword
        try {
            [void]$command.ExecuteNonQuery()
        }
        finally {
            $command.Dispose()
        }
        Set-ItemProperty -LiteralPath $Instance.RegistryPath -Name LoginMode -Value 2 -Type DWord
    }
    finally {
        $shutdown = $null
        try {
            if ($connection) {
                $shutdown = $connection.CreateCommand()
                $shutdown.CommandText = 'SHUTDOWN'
                [void]$shutdown.ExecuteNonQuery()
            }
        }
        catch {
        }
        finally {
            if ($shutdown) {
                $shutdown.Dispose()
            }
            if ($connection) {
                $connection.Dispose()
            }
        }
        if ($serviceStopped) {
            if (-not (Wait-SqlServiceStopped)) {
                Stop-Service -Name 'MSSQLSERVER' -Force
                if (-not (Wait-SqlServiceStopped)) {
                    throw [System.TimeoutException]::new()
                }
            }
            Start-Service -Name 'MSSQLSERVER'
            Wait-SqlService
            Start-SqlDependents $dependentServices
        }
    }
    if (-not (Test-SqlAdminLogin)) {
        throw [System.InvalidOperationException]::new()
    }
    return $true
}

function Restart-SqlInstance {
    $dependentServices = Get-RunningSqlDependents
    Restart-Service -Name 'MSSQLSERVER' -Force
    Wait-SqlService
    Start-SqlDependents $dependentServices
}

function Set-SqlNetwork([object]$Instance) {
    $tcp = Join-Path $Instance.RegistryPath 'SuperSocketNetLib\Tcp'
    $all = Join-Path $tcp 'IPAll'
    $changed = $false
    foreach ($setting in @(
        @{Path = $tcp; Name = 'Enabled'; Value = 1},
        @{Path = $all; Name = 'TcpPort'; Value = '1433'},
        @{Path = $all; Name = 'TcpDynamicPorts'; Value = ''}
    )) {
        $current = Get-ItemPropertyValue -LiteralPath $setting.Path -Name $setting.Name `
            -ErrorAction SilentlyContinue
        if ($current -ne $setting.Value) {
            Set-ItemProperty -LiteralPath $setting.Path -Name $setting.Name -Value $setting.Value
            $changed = $true
        }
    }
    return $changed
}

function ConvertTo-SqlFirewallAddress([string]$Address) {
    if ($Address -notmatch '^(.+)/((?:\d{1,3}\.){3}\d{1,3})$') {
        return $Address
    }
    $network = $Matches[1]
    $mask = [System.Net.IPAddress]::Parse($Matches[2]).GetAddressBytes()
    $prefix = 0
    $zeroSeen = $false
    foreach ($octet in $mask) {
        for ($bit = 7; $bit -ge 0; $bit--) {
            if (($octet -band (1 -shl $bit)) -ne 0) {
                if ($zeroSeen) {
                    return $Address
                }
                $prefix++
            }
            else {
                $zeroSeen = $true
            }
        }
    }
    return "$network/$prefix"
}

function Set-SqlFirewall {
    $name = 'Critical Path SQL TCP 1433'
    $expected = @($NetworkPrefix, $PodPrefix) |
        ForEach-Object { ConvertTo-SqlFirewallAddress $_ } |
        Sort-Object -Unique
    $existing = Get-NetFirewallRule -Name $name -ErrorAction SilentlyContinue
    $changed = $false
    $portFilters = Get-NetFirewallPortFilter -Protocol TCP |
        Where-Object { @($_.LocalPort) -contains '1433' }
    $allowRules = @($portFilters |
        ForEach-Object { Get-NetFirewallRule -AssociatedNetFirewallPortFilter $_ } |
        Where-Object { $_.Direction -eq 'Inbound' -and $_.Action -eq 'Allow' })
    foreach ($rule in $allowRules) {
        if ($rule.Name -ne $name) {
            Remove-NetFirewallRule -Name $rule.Name
            $changed = $true
        }
    }
    if ($existing) {
        $port = Get-NetFirewallPortFilter -AssociatedNetFirewallRule $existing
        $address = Get-NetFirewallAddressFilter -AssociatedNetFirewallRule $existing
        $actual = @($address.RemoteAddress |
            ForEach-Object { ConvertTo-SqlFirewallAddress $_ } |
            Sort-Object -Unique)
        if ($existing.Enabled -eq 'True' -and $existing.Direction -eq 'Inbound' `
            -and $existing.Action -eq 'Allow' -and $existing.Profile -eq 'Any' `
            -and $port.Protocol -eq 'TCP' `
            -and -not (Compare-Object @('1433') @($port.LocalPort)) `
            -and -not (Compare-Object $expected $actual)) {
            return $changed
        }
    }
    if ($existing) { Remove-NetFirewallRule -Name $name }
    New-NetFirewallRule -Name $name -DisplayName $name -Direction Inbound -Action Allow `
        -Protocol TCP -LocalPort 1433 -RemoteAddress $expected -Profile Any | Out-Null
    return $true
}

function Set-SqlCertificate([object]$Instance) {
    $script:TempDirectory = Join-Path $env:TEMP "cp-sql-config-$([Guid]::NewGuid().ToString('N'))"
    $null = New-Item -ItemType Directory -Path $script:TempDirectory
    $acl = [System.Security.AccessControl.DirectorySecurity]::new()
    $acl.SetAccessRuleProtection($true, $false)
    $inheritance = [System.Security.AccessControl.InheritanceFlags]::ContainerInherit -bor
        [System.Security.AccessControl.InheritanceFlags]::ObjectInherit
    $system = [System.Security.Principal.SecurityIdentifier]::new('S-1-5-18')
    $administrators = [System.Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
    foreach ($principal in @($system, $administrators)) {
        $rule = [System.Security.AccessControl.FileSystemAccessRule]::new(
            $principal, [System.Security.AccessControl.FileSystemRights]::FullControl,
            $inheritance, [System.Security.AccessControl.PropagationFlags]::None,
            [System.Security.AccessControl.AccessControlType]::Allow
        )
        $acl.AddAccessRule($rule)
    }
    Set-Acl -LiteralPath $script:TempDirectory -AclObject $acl
    $pfxPath = Join-Path $script:TempDirectory 'tierb-sql-server.pfx'
    $caPath = Join-Path $script:TempDirectory 'tierb-sql-ca.cer'
    $script:TempFiles.Add($pfxPath)
    $script:TempFiles.Add($caPath)
    [IO.File]::WriteAllBytes($pfxPath, [Convert]::FromBase64String($CertificatePfx))
    [IO.File]::WriteAllBytes($caPath, [Convert]::FromBase64String($CaCertificate))
    $password = ConvertTo-SecureString -String $CertificatePassword -AsPlainText -Force
    $ca = [System.Security.Cryptography.X509Certificates.X509Certificate2]::new($caPath)
    $store = [System.Security.Cryptography.X509Certificates.X509Store]::new(
        [System.Security.Cryptography.X509Certificates.StoreName]::Root,
        [System.Security.Cryptography.X509Certificates.StoreLocation]::LocalMachine
    )
    $store.Open([System.Security.Cryptography.X509Certificates.OpenFlags]::ReadWrite)
    try {
        if (-not ($store.Certificates | Where-Object { $_.Thumbprint -eq $ca.Thumbprint })) {
            $store.Add($ca)
            $script:AddedCaThumbprint = $ca.Thumbprint
        }
        $script:ExpectedCaThumbprint = $ca.Thumbprint
    }
    finally {
        $store.Close()
        $ca.Dispose()
    }

    $importParameters = @{
        FilePath = $pfxPath
        Password = $password
        CertStoreLocation = 'Cert:\LocalMachine\My'
    }
    $imported = Import-PfxCertificate @importParameters
    $certificate = $imported | Where-Object { $_.HasPrivateKey } | Select-Object -First 1
    if (-not $certificate -or $certificate.PublicKey.Oid.Value -ne '1.2.840.113549.1.1.1' `
        -or $certificate.PublicKey.Key.KeySize -ne 2048) {
        throw [System.Security.Cryptography.CryptographicException]::new()
    }
    # The usages come from the certificate extension itself; the EnhancedKeyUsageList property
    # that PowerShell adds holds the identifiers as strings.
    $ekuExtension = $certificate.Extensions |
        Where-Object { $_.Oid.Value -eq '2.5.29.37' } |
        Select-Object -First 1
    $eku = @()
    if ($ekuExtension) {
        $eku = @([System.Security.Cryptography.X509Certificates.X509EnhancedKeyUsageExtension]::new(
            $ekuExtension, $ekuExtension.Critical).EnhancedKeyUsages | ForEach-Object { $_.Value })
    }
    $keyUsage = $certificate.Extensions |
        Where-Object { $_.Oid.Value -eq '2.5.29.15' } |
        Select-Object -First 1
    $san = $certificate.Extensions |
        Where-Object { $_.Oid.Value -eq '2.5.29.17' } |
        Select-Object -First 1
    if (-not $keyUsage -or -not $san) {
        throw [System.Security.Cryptography.CryptographicException]::new()
    }
    $usage = [int]([System.Security.Cryptography.X509Certificates.X509KeyUsageExtension]::new(
        $keyUsage, $keyUsage.Critical).KeyUsages)
    if ('1.3.6.1.5.5.7.3.1' -notin $eku -or ($usage -band 0x80) -eq 0 `
        -or ($usage -band 0x20) -eq 0) {
        throw [System.Security.Cryptography.CryptographicException]::new()
    }
    if ($HostName -notin @($certificate.DnsNameList | ForEach-Object { $_.Unicode })) {
        throw [System.Security.Cryptography.CryptographicException]::new()
    }
    $key = $certificate.PrivateKey
    if (-not ($key -is [System.Security.Cryptography.RSACryptoServiceProvider]) `
        -or $key.CspKeyContainerInfo.KeyNumber -ne
        [System.Security.Cryptography.KeyNumber]::Exchange) {
        throw [System.Security.Cryptography.CryptographicException]::new()
    }
    $chain = [System.Security.Cryptography.X509Certificates.X509Chain]::new()
    try {
        $chain.ChainPolicy.RevocationMode =
            [System.Security.Cryptography.X509Certificates.X509RevocationMode]::NoCheck
        if (-not $chain.Build($certificate) -or
            $chain.ChainElements[$chain.ChainElements.Count - 1].Certificate.Thumbprint -ne
            $script:ExpectedCaThumbprint) {
            throw [System.Security.Cryptography.CryptographicException]::new()
        }
    }
    finally {
        $chain.Dispose()
    }
    $script:CertificateThumbprint = $certificate.Thumbprint
    $keyPath = Join-Path "$env:ProgramData\Microsoft\Crypto\RSA\MachineKeys" `
        $key.CspKeyContainerInfo.UniqueKeyContainerName
    $serviceAccount = (Get-CimInstance -ClassName Win32_Service -Filter "Name='MSSQLSERVER'").StartName
    if (-not $serviceAccount -or -not (Test-Path -LiteralPath $keyPath)) {
        throw [System.Security.Cryptography.CryptographicException]::new()
    }
    & icacls.exe $keyPath /grant "$($serviceAccount):(R)" > $null 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw [System.ComponentModel.Win32Exception]::new($LASTEXITCODE)
    }

    $tls = Join-Path $Instance.RegistryPath 'SuperSocketNetLib'
    $changed = $false
    $thumbprint = $script:CertificateThumbprint.ToLowerInvariant()
    if ((Get-ItemPropertyValue -LiteralPath $tls -Name Certificate `
            -ErrorAction SilentlyContinue) -ne $thumbprint) {
        Set-ItemProperty -LiteralPath $tls -Name Certificate -Value $thumbprint
        $changed = $true
    }
    if ((Get-ItemPropertyValue -LiteralPath $tls -Name ForceEncryption `
            -ErrorAction SilentlyContinue) -ne 1) {
        Set-ItemProperty -LiteralPath $tls -Name ForceEncryption -Value 1
        $changed = $true
    }
    # Earlier server certificates of this host from the same CA are replaced; the issued
    # certificates have an empty subject, so the subject alone would match unrelated ones.
    foreach ($old in Get-ChildItem 'Cert:\LocalMachine\My' |
        Where-Object {
            $_.Thumbprint -ne $certificate.Thumbprint -and $_.Issuer -eq $certificate.Issuer -and
            @($_.DnsNameList | ForEach-Object { $_.Unicode }) -contains $HostName
        }) {
        Remove-Item -LiteralPath $old.PSPath -DeleteKey
        $changed = $true
    }

    return $changed
}

function Test-SqlServer {
    $builder = [System.Data.SqlClient.SqlConnectionStringBuilder]::new()
    $builder['Data Source'] = "tcp:${HostName},1433"
    $builder['Initial Catalog'] = 'master'
    $builder['User ID'] = 'cpadmin'
    $builder['Password'] = $SqlAdminPassword
    $builder['Encrypt'] = $true
    $builder['TrustServerCertificate'] = $false
    $builder['Connect Timeout'] = 10
    $builder['Pooling'] = $false
    $builder['Application Name'] = 'CP_SQL_CONFIG_CHECK'
    $deadline = [DateTime]::UtcNow.AddMinutes(3)
    while ([DateTime]::UtcNow -lt $deadline) {
        $connection = [System.Data.SqlClient.SqlConnection]::new($builder.ConnectionString)
        try {
            $connection.Open()
            return
        }
        catch {
            Start-Sleep -Seconds 5
        }
        finally {
            $connection.Dispose()
        }
    }
    throw [System.TimeoutException]::new()
}

try {
    $instance = Get-SqlInstance
    $null = Invoke-ConfigStep 'login' { Set-SqlLogin $instance }
    if ($script:Failed) { exit 1 }
    $networkChanged = Invoke-ConfigStep 'network' { Set-SqlNetwork $instance }
    if ($script:Failed) { exit 1 }
    $null = Invoke-ConfigStep 'firewall' { Set-SqlFirewall }
    if ($script:Failed) { exit 1 }
    $certificateChanged = Invoke-ConfigStep 'certificate' { Set-SqlCertificate $instance }
    if ($script:Failed) { exit 1 }
    if ($networkChanged -or $certificateChanged) {
        Restart-SqlInstance
    }
    try {
        Test-SqlServer
        Write-ConfigLine 'sql-config check: passed'
    }
    catch {
        $code = if ($_.Exception.HResult -ne 0) {
            [Math]::Abs([int]$_.Exception.HResult)
        } else {
            1
        }
        Write-ConfigLine "sql-config check: failed ${code} $(Get-FailureDetail $_)"
        exit 1
    }
}
catch {
    if (-not $script:Failed) {
        $code = if ($_.Exception.HResult -ne 0) {
            [Math]::Abs([int]$_.Exception.HResult)
        } else {
            1
        }
        Write-ConfigLine "sql-config instance: failed ${code} $(Get-FailureDetail $_)"
    }
    exit 1
}
finally {
    if ($script:AddedCaThumbprint) {
        $store = [System.Security.Cryptography.X509Certificates.X509Store]::new(
            [System.Security.Cryptography.X509Certificates.StoreName]::Root,
            [System.Security.Cryptography.X509Certificates.StoreLocation]::LocalMachine
        )
        $store.Open([System.Security.Cryptography.X509Certificates.OpenFlags]::ReadWrite)
        try {
            $toRemove = $store.Certificates |
                Where-Object { $_.Thumbprint -eq $script:AddedCaThumbprint }
            if ($toRemove) { $store.Remove($toRemove) }
        }
        finally {
            $store.Close()
        }
    }
    foreach ($file in $script:TempFiles) {
        Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue
    }
    if ($script:TempDirectory) {
        Remove-Item -LiteralPath $script:TempDirectory -Force -Recurse -ErrorAction SilentlyContinue
    }
}
