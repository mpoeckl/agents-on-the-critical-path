param(
    [string]$Address,
    [int]$Port
)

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
