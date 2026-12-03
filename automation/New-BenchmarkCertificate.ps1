[CmdletBinding()]
param([Parameter(Mandatory)][string]$OutputDirectory)
$ErrorActionPreference = 'Stop'
if (-not $env:TASKFLOW_BENCH_CERT_PASSWORD) { throw 'An ephemeral certificate password is required' }
$null = New-Item -ItemType Directory -Path $OutputDirectory -Force
$rsa = [Security.Cryptography.RSA]::Create(2048)
try {
    $request = [Security.Cryptography.X509Certificates.CertificateRequest]::new(
        'CN=localhost', $rsa, [Security.Cryptography.HashAlgorithmName]::SHA256,
        [Security.Cryptography.RSASignaturePadding]::Pkcs1)
    $san = [Security.Cryptography.X509Certificates.SubjectAlternativeNameBuilder]::new()
    $san.AddDnsName('localhost')
    $san.AddIpAddress([Net.IPAddress]::Loopback)
    $request.CertificateExtensions.Add($san.Build())
    $certificate = $request.CreateSelfSigned([DateTimeOffset]::UtcNow.AddMinutes(-1), [DateTimeOffset]::UtcNow.AddHours(2))
    try {
        [IO.File]::WriteAllBytes((Join-Path $OutputDirectory 'localhost.pfx'),
            $certificate.Export([Security.Cryptography.X509Certificates.X509ContentType]::Pfx, $env:TASKFLOW_BENCH_CERT_PASSWORD))
        [IO.File]::WriteAllText((Join-Path $OutputDirectory 'localhost.crt'), $certificate.ExportCertificatePem())
    } finally { $certificate.Dispose() }
} finally { $rsa.Dispose() }
# The certificate is never added to a Windows certificate store.
