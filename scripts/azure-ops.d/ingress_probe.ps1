param(
    [string]$Address,
    [int]$Port,
    [string]$Diagnose = 'false'
)

if ($Diagnose -eq 'true') {
    $evidence = [ordered]@{
        ipv4 = 'unavailable'
        prefix = 'unavailable'
        routeSource = 'unavailable'
        routePrefix = 'unavailable'
        nextHop = 'unavailable'
        neighbour = 'unavailable'
    }
    try {
        $chosen = @(Find-NetRoute -RemoteIPAddress $Address -ErrorAction Stop)
        $route = $chosen | Where-Object {
            $_.PSObject.Properties.Name -contains 'DestinationPrefix'
        } | Select-Object -First 1
        $source = $chosen | Where-Object {
            $_.PSObject.Properties.Name -contains 'IPAddress'
        } | Select-Object -First 1
        if ($source) {
            $evidence.ipv4 = [string]$source.IPAddress
            $evidence.prefix = [string]$source.PrefixLength
            $evidence.routeSource = [string]$source.IPAddress
        }
        if ($route) {
            $evidence.routePrefix = [string]$route.DestinationPrefix
            $evidence.nextHop = [string]$route.NextHop
            $neighbour = Get-NetNeighbor -AddressFamily IPv4 -IPAddress $Address `
                -InterfaceIndex $route.InterfaceIndex -ErrorAction SilentlyContinue |
                Select-Object -First 1
            if ($neighbour) { $evidence.neighbour = [string]$neighbour.State }
        }
    } catch {
        # Only allowlisted network fields are returned, never exception content.
    }
    $evidence | ConvertTo-Json -Compress
    return
}

$result = 'no tls-error'
$client = $null
$tls = $null
try {
    $client = [System.Net.Sockets.TcpClient]::new()
    $connect = $client.ConnectAsync($Address, $Port)
    if (-not $connect.Wait(10000)) {
        $result = 'timeout timeout'
    } else {
        $stream = $client.GetStream()
        $stream.ReadTimeout = 10000
        $stream.WriteTimeout = 10000
        $tls = [System.Net.Security.SslStream]::new(
            $stream, $false, { $true }
        )
        $tls.AuthenticateAsClient('decision-api.critical-path.local')
        $result = 'yes tls-ok'
    }
} catch {
    $result = 'no tls-error'
} finally {
    if ($tls) { $tls.Dispose() }
    if ($client) { $client.Dispose() }
}
Write-Output $result
