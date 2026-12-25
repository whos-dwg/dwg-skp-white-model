param([Parameter(Mandatory=$true)][string]$SourcePath,[string]$HandlesJson='[]')
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
. (Join-Path $PSScriptRoot 'CadReadIdentity2026.ps1')
$connection=Connect-ActiveAutoCAD
$application=$connection.Application
$captured=Get-CadReadDocument $application $connection.ProgId
$document=$captured.Document;$identity=$captured.Context
# Route checks preserve either a nonempty or empty native selection.
$proof=Confirm-CadReadIdentity $identity $SourcePath $false
$state=[ordered]@{}
$block=Read-CadIdentityValue {$document.GetVariable('BLOCKEDITOR')}
$refedit=Read-CadIdentityValue {$document.GetVariable('REFEDITNAME')}
$space=Read-CadIdentityValue {$document.ActiveSpace}
$command=Read-CadIdentityValue {$document.GetVariable('CMDACTIVE')}
if($block.success -and (Test-CadIdentityInteger $block.value) -and $block.value -in @(0,1)){$state.block_editor=$block.value -eq 1}
if($refedit.success -and $refedit.value -is [string]){$state.refedit_name=$refedit.value}
if($space.success -and (Test-CadIdentityInteger $space.value)){$state.active_space_code=[int]$space.value}
if($command.success -and (Test-CadIdentityInteger $command.value)){$state.command_active=[int]$command.value}
$placements=@()
# Owner reads require explicitly supplied handles and the verified source document.
foreach($handle in ($HandlesJson|ConvertFrom-Json)) {
 $row=[ordered]@{handle=[string]$handle}
 try {
  $entity=$document.HandleToObject([string]$handle)
  $owner=$document.ObjectIDToObject($entity.OwnerID)
  $row.owner_block=[string]$owner.Name
  $row.owner_id=[string]$entity.OwnerID
 }catch{$row.error=$_.Exception.Message}
 $placements+=,$row
}
$again=Get-CadReadDocument $application $connection.ProgId
$null=Confirm-CadReadIdentity $again.Context $SourcePath $false
[ordered]@{schema='dwg-cad-route-context-v1';observed_at_utc=[DateTime]::UtcNow.ToString('o');
 document=@{path=$proof.actual_source_path};context=$state;selection_count=[int]$again.Context.pickfirst_count.value;
 placements=@($placements);placement_read=(@($HandlesJson|ConvertFrom-Json).Count -gt 0);
 read_errors=@{block_editor=$block;refedit_name=$refedit;active_space_code=$space;command_active=$command};
 selection_geometry_read=$false;document_written=$false}|ConvertTo-Json -Depth 12
