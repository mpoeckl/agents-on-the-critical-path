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
        Write-ConfigLine "sql-config ${Name}: failed ${code}"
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
    $builder = [System.Data.SqlClient.SqlConnectionStringBuilder]::new()
    $builder.DataSource = $Server
    $builder.InitialCatalog = 'master'
    $builder.UserID = 'cpadmin'
    $builder.Password = $SqlAdminPassword
    $builder.ApplicationName = 'CP_SQL_CONFIG_BOOTSTRAP'
    $builder.ConnectTimeout = 10
    $builder.Encrypt = $Encrypt
    $builder.TrustServerCertificate = $TrustCertificate
    return [System.Data.SqlClient.SqlConnection]::new($builder.ConnectionString)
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
        $connection = [System.Data.SqlClient.SqlConnection]::new(
            'Server=localhost;Integrated Security=SSPI;Initial Catalog=master;Connect Timeout=2;Encrypt=False;TrustServerCertificate=True;Application Name=CP_SQL_CONFIG_BOOTSTRAP'
        )
        try {
            $connection.Open()
            return
        }
        catch {
            Start-Sleep -Seconds 2
        }
        finally {
            $connection.Dispose()
        }
    }
    throw [System.TimeoutException]::new()
}

function Set-SqlLogin([object]$Instance) {
    $loginMode = [int](Get-ItemPropertyValue -LiteralPath $Instance.RegistryPath -Name LoginMode)
    if ($loginMode -eq 2 -and (Test-SqlAdminLogin)) {
        return $false
    }
    Stop-Service -Name 'MSSQLSERVER' -Force
    $process = $null
    $connection = $null
    try {
        $process = Start-Process -FilePath $Instance.Binary `
            -ArgumentList '-mCP_SQL_CONFIG_BOOTSTRAP' -PassThru -WindowStyle Hidden
        $deadline = [DateTime]::UtcNow.AddMinutes(5)
        while ([DateTime]::UtcNow -lt $deadline) {
            try {
                $connection = [System.Data.SqlClient.SqlConnection]::new(
                    'Server=localhost;Integrated Security=SSPI;Initial Catalog=master;Connect Timeout=2;Encrypt=False;TrustServerCertificate=True;Application Name=CP_SQL_CONFIG_BOOTSTRAP'
                )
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
        $password = $SqlAdminPassword.Replace("'", "''")
        $command = $connection.CreateCommand()
        $command.CommandText = @"
IF NOT EXISTS (SELECT 1 FROM sys.server_principals WHERE name = N'cpadmin')
    CREATE LOGIN [cpadmin] WITH PASSWORD = N'$password', CHECK_POLICY = ON;
ELSE
    ALTER LOGIN [cpadmin] WITH PASSWORD = N'$password', CHECK_POLICY = ON;
ALTER LOGIN [cpadmin] ENABLE;
IF IS_SRVROLEMEMBER(N'sysadmin', N'cpadmin') <> 1
    ALTER SERVER ROLE [sysadmin] ADD MEMBER [cpadmin];
"@
        try {
            [void]$command.ExecuteNonQuery()
        }
        finally {
            $command.Dispose()
            $connection.Dispose()
            $connection = $null
        }
        Set-ItemProperty -LiteralPath $Instance.RegistryPath -Name LoginMode -Value 2
    }
    finally {
        if ($connection) { $connection.Dispose() }
        if ($process -and -not $process.HasExited) { Stop-Process -Id $process.Id -Force }
        Start-Service -Name 'MSSQLSERVER'
    }
    Wait-SqlService
    if (-not (Test-SqlAdminLogin)) {
        throw [System.InvalidOperationException]::new()
    }
    return $true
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

function Set-SqlFirewall {
    $name = 'Critical Path SQL TCP 1433'
    $expected = @($NetworkPrefix, $PodPrefix) | Sort-Object -Unique
    $existing = Get-NetFirewallRule -Name $name -ErrorAction SilentlyContinue
    $changed = $false
    foreach ($rule in Get-NetFirewallRule -Direction Inbound -Action Allow) {
        if ($rule.Name -eq $name) {
            continue
        }
        $port = Get-NetFirewallPortFilter -AssociatedNetFirewallRule $rule
        if ($port.Protocol -eq 'TCP' -and @($port.LocalPort) -contains '1433') {
            Remove-NetFirewallRule -Name $rule.Name
            $changed = $true
        }
    }
    if ($existing) {
        $port = Get-NetFirewallPortFilter -AssociatedNetFirewallRule $existing
        $address = Get-NetFirewallAddressFilter -AssociatedNetFirewallRule $existing
        $actual = @($address.RemoteAddress | Sort-Object -Unique)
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
    $eku = @($certificate.EnhancedKeyUsageList | ForEach-Object { $_.ObjectId.Value })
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
        [System.Security.Cryptography.CspKeyContainerInfo+KeyNumber]::Exchange) {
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
    if ((Get-ItemPropertyValue -LiteralPath $tls -Name Certificate `
            -ErrorAction SilentlyContinue) -ne $script:CertificateThumbprint) {
        Set-ItemProperty -LiteralPath $tls -Name Certificate -Value $script:CertificateThumbprint
        $changed = $true
    }
    if ((Get-ItemPropertyValue -LiteralPath $tls -Name ForceEncryption `
            -ErrorAction SilentlyContinue) -ne 1) {
        Set-ItemProperty -LiteralPath $tls -Name ForceEncryption -Value 1
        $changed = $true
    }
    foreach ($old in Get-ChildItem 'Cert:\LocalMachine\My' |
        Where-Object { $_.Subject -eq $certificate.Subject -and $_.Thumbprint -ne $certificate.Thumbprint }) {
        Remove-Item -LiteralPath $old.PSPath
        $changed = $true
    }

    return $changed
}

function Test-SqlServer {
    $builder = [System.Data.SqlClient.SqlConnectionStringBuilder]::new()
    $builder.DataSource = "tcp:${HostName},1433"
    $builder.InitialCatalog = 'master'
    $builder.UserID = 'cpadmin'
    $builder.Password = $SqlAdminPassword
    $builder.Encrypt = $true
    $builder.TrustServerCertificate = $false
    $builder.ConnectTimeout = 10
    $builder.ApplicationName = 'CP_SQL_CONFIG_CHECK'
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
        Restart-Service -Name 'MSSQLSERVER'
        Wait-SqlService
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
        Write-ConfigLine "sql-config check: failed ${code}"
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
        Write-ConfigLine "sql-config instance: failed ${code}"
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
