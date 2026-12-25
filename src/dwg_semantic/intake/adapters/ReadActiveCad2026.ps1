param([Parameter(Mandatory=$true)][string]$SourcePath,
 [Parameter(Mandatory=$true)][string]$AssemblyPath,[Parameter(Mandatory=$true)][string]$RequestPath,
 [ValidatePattern('^DWGLAYEREDSNAPSHOT(_[0-9A-F]{8})?$')][string]$SnapshotCommand='DWGLAYEREDSNAPSHOT')
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
. (Join-Path $PSScriptRoot 'CadReadIdentity2026.ps1')
$contextPath=[IO.Path]::ChangeExtension($RequestPath,'.helper-context.json')
$context=[ordered]@{schema='dwg-cad-reader-identity-v1';step='connecting';command_submitted=$false;observed_at_utc=[DateTime]::UtcNow.ToString('o')}

function LispString([string]$Value){'"'+$Value.Replace('\','\\').Replace('"','\"')+'"'}

function New-CadSnapshotExpression([string]$Dll,[string]$Request,[string]$Command) {
 $requestData=Get-Content -Raw -LiteralPath $Request -Encoding utf8 | ConvertFrom-Json
 $output=[IO.Path]::GetFullPath($requestData.output)
 if(-not [string]::Equals([IO.Path]::GetDirectoryName($output),[IO.Path]::GetDirectoryName($Request),[StringComparison]::OrdinalIgnoreCase) -or
     [IO.File]::Exists($output)) {throw 'Snapshot output must be a new sibling file'}
 $dllLiteral=LispString $Dll.Replace('\','/')
 $directoryLiteral=LispString ([IO.Path]::GetDirectoryName($Dll).Replace('\','/'))
 $requestLiteral=LispString $Request.Replace('\','/')
 $outputLiteral=LispString $output.Replace('\','/')
 $tempLiteral=LispString ($output.Replace('\','/')+'.'+[guid]::NewGuid().ToString('N')+'.tmp')
 $commandLiteral=LispString $Command
 $errors=@{
  busy='AutoCAD is running another command. Wait until the command line is idle and retry.'
  secure='SECURELOAD=2 blocks this reader location. Have the CAD administrator approve its directory in TRUSTEDPATHS or use an approved reader cache.'
  readonly='TRUSTEDPATHS is read-only or rejected the reader location. Have the CAD administrator approve the directory in TRUSTEDPATHS or use an approved reader cache.'
  restore='AutoCAD could not restore TRUSTEDPATHS after NETLOAD. Check and restore the prior setting before retrying.'
  load='AutoCAD could not load the reader or execute the snapshot command. Check the AutoCAD command log, trusted location and matching .NET version.'
 }
 foreach($key in @($errors.Keys)) {
  $errors[$key]=LispString (@{success=$false;request_id=$requestData.request_id;error=$errors[$key]} | ConvertTo-Json -Compress)
 }
 # Keep trust changes and restoration in the document command context. The
 # error response is published by CAD as well, even if SendCommand returned early.
 $expression=@"
((lambda (dll directory request output temporary snapshot / old base trusted setup restored result issue stream)
  (cond
    ((/= 0 (logand 31 (getvar "CMDACTIVE"))) (setq issue $($errors.busy)))
    (T
      (setq old (getvar "TRUSTEDPATHS") trusted (findtrustedfile dll))
      (cond
        (trusted nil)
        ((= 2 (getvar "SECURELOAD")) (setq issue $($errors.secure)))
        (T
          (setq base (vl-string-right-trim ";" old))
          (setq setup (vl-catch-all-apply 'setvar
            (list "TRUSTEDPATHS" (if (member base '("" ".")) directory (strcat base ";" directory)))))
          (if (vl-catch-all-error-p setup) (setq issue $($errors.readonly)))))
      (if (not issue) (vl-catch-all-apply 'command-s (list "_.NETLOAD" dll)))
      (if (not (equal old (getvar "TRUSTEDPATHS")))
        (setq restored (vl-catch-all-apply 'setvar (list "TRUSTEDPATHS" old))))
      (cond
        ((or (vl-catch-all-error-p restored) (not (equal old (getvar "TRUSTEDPATHS"))))
          (setq issue $($errors.restore)))
        ((not issue)
          (setq result (vl-catch-all-apply 'command-s (list snapshot request)))
          (if (or (vl-catch-all-error-p result) (not (findfile output)))
            (setq issue $($errors.load)))))))
  (if (and issue (not (findfile output)))
    (progn
      (setq stream (open temporary "w"))
      (if stream
        (progn (write-line issue stream) (close stream)
          (if (not (vl-file-rename temporary output)) (vl-file-delete temporary))))))
  (princ))
  $dllLiteral
  $directoryLiteral
  $requestLiteral
  $outputLiteral
  $tempLiteral
  $commandLiteral)
"@
 # Keep continuation lines below the CAD command input limit. AutoCAD reads
 # the complete lambda before evaluation, so the trust window stays synchronous.
 return $expression
}

try {
 $connection=Connect-ActiveAutoCAD
 $captured=Get-CadReadDocument $connection.Application $connection.ProgId
 $document=$captured.Document;$context=$captured.Context
 $context.step='identity_captured';$context.command_submitted=$false
 [IO.File]::WriteAllText($contextPath,($context|ConvertTo-Json -Depth 12),[Text.UTF8Encoding]::new($false))
 $requestData=Get-Content -Raw -LiteralPath $RequestPath -Encoding utf8 | ConvertFrom-Json
 $allowPickfirst=$requestData.allow_pickfirst -eq $true
 $context.identity=Confirm-CadReadIdentity $context $SourcePath (-not $allowPickfirst)
 $commandActive=$document.GetVariable('CMDACTIVE')
 if(-not(Test-CadIdentityInteger $commandActive) -or $commandActive -ne 0) {
  throw 'AutoCAD is running another command. Wait until the command line is idle and retry.'
 }
 foreach($variable in @('BLOCKEDITOR','REFEDITNAME')) {
  $value=$document.GetVariable($variable)
  if(($variable -eq 'BLOCKEDITOR' -and (-not(Test-CadIdentityInteger $value) -or $value -ne 0)) -or
     ($variable -eq 'REFEDITNAME' -and ($value -isnot [string] -or $value.Length -ne 0))) {
   throw ('Live complete read does not support block/reference editing: '+$variable)
  }
 }
 if($document.ActiveSpace -ne 1){throw 'Live complete read requires model space'}
 $context.step='identity_verified'
 [IO.File]::WriteAllText($contextPath,($context|ConvertTo-Json -Depth 12),[Text.UTF8Encoding]::new($false))
 $command=New-CadSnapshotExpression ([IO.Path]::GetFullPath($AssemblyPath)) ([IO.Path]::GetFullPath($RequestPath)) $SnapshotCommand
 $context.step='submitting'
 $context.submission_attempted=$true
 [IO.File]::WriteAllText($contextPath,($context|ConvertTo-Json -Depth 12),[Text.UTF8Encoding]::new($false))
 $document.SendCommand(($command -replace '\r?\n',[char]13)+[char]13)
 $context.command_submitted=$true;$context.step='submission_returned'
}catch{
 $context.error=$_.Exception.Message;$context.hresult=$_.Exception.HResult
 throw
}finally{
 $context.finished_at_utc=[DateTime]::UtcNow.ToString('o')
 [IO.File]::WriteAllText($contextPath,($context|ConvertTo-Json -Depth 12),[Text.UTF8Encoding]::new($false))
}
