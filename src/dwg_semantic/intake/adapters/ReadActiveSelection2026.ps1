param(
    [Parameter(Mandatory=$true)][string]$SourcePath,
    [Parameter(Mandatory=$true)][string]$OutputPath
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'CadReadIdentity2026.ps1')

function Read-ModelSpaceState($Document) {
    $block = $Document.GetVariable('BLOCKEDITOR')
    $refedit = $Document.GetVariable('REFEDITNAME')
    $space = $Document.ActiveSpace
    $command = $Document.GetVariable('CMDACTIVE')
    $units = $Document.GetVariable('INSUNITS')
    if (!(Test-CadIdentityInteger $block) -or $block -ne 0 -or
        $refedit -isnot [string] -or $refedit -ne '' -or
        !(Test-CadIdentityInteger $space) -or $space -ne 1 -or
        !(Test-CadIdentityInteger $command) -or $command -ne 0 -or
        !(Test-CadIdentityInteger $units)) {
        throw 'Pickfirst requires idle model space with no block or reference edit.'
    }
    return @{block_editor=$false; refedit_name=$refedit; active_space_code=[int]$space;
        command_active=[int]$command; insertion_units_code=[int]$units}
}

function Read-EntityGeometry($Entity, [string]$Kind) {
    switch ($Kind) {
        'AcDbLine' {
            return @{StartPoint=[double[]]$Entity.StartPoint; EndPoint=[double[]]$Entity.EndPoint;
                Length=[double]$Entity.Length; Normal=[double[]]$Entity.Normal; Thickness=[double]$Entity.Thickness}
        }
        {$_ -in @('AcDbPolyline','AcDb2dPolyline')} {
            $coordinates = [double[]]$Entity.Coordinates
            $stride = if ($Kind -eq 'AcDbPolyline') {2} else {3}
            if ($coordinates.Count -lt 2*$stride -or $coordinates.Count % $stride -ne 0) {
                throw 'Incomplete polyline coordinates.'
            }
            $closed = [bool]$Entity.Closed
            $segments = $coordinates.Count / $stride
            if (!$closed) { $segments-- }
            $bulges = for ($j=0; $j -lt $segments; $j++) { [double]$Entity.GetBulge($j) }
            $geometry = @{Coordinates=$coordinates; Closed=$closed; Bulges=@($bulges);
                Normal=[double[]]$Entity.Normal; Elevation=[double]$Entity.Elevation;
                ConstantWidth=[double]$Entity.ConstantWidth; Thickness=[double]$Entity.Thickness;
                Length=[double]$Entity.Length}
            if ($closed) { $geometry.Area = [double]$Entity.Area }
            return $geometry
        }
        'AcDbArc' {
            return @{Center=[double[]]$Entity.Center; Radius=[double]$Entity.Radius;
                StartPoint=[double[]]$Entity.StartPoint; EndPoint=[double[]]$Entity.EndPoint;
                StartAngle=[double]$Entity.StartAngle; EndAngle=[double]$Entity.EndAngle;
                Normal=[double[]]$Entity.Normal; Thickness=[double]$Entity.Thickness}
        }
        'AcDbCircle' {
            return @{Center=[double[]]$Entity.Center; Radius=[double]$Entity.Radius;
                Normal=[double[]]$Entity.Normal; Thickness=[double]$Entity.Thickness}
        }
        default { throw "Pickfirst geometry for ${Kind} requires whole-model mode or separate plan/apply snapshots." }
    }
}

$connection = Connect-ActiveAutoCAD
$application = $connection.Application
$captured = Get-CadReadDocument $application $connection.ProgId
$proof = Confirm-CadReadIdentity $captured.Context $SourcePath $false
$document = $captured.Document
$state = Read-ModelSpaceState $document
$selection = $document.PickfirstSelectionSet
$count = [int]$captured.Context.pickfirst_count.value
$observed = [DateTime]::UtcNow.ToString('o')
$objects = @(
    for ($i=0; $i -lt $count; $i++) {
        $entity = $selection.Item($i)
        $minimum = $null
        $maximum = $null
        $null = $entity.GetBoundingBox([ref]$minimum, [ref]$maximum)
        if (@($minimum).Count -ne 3 -or @($maximum).Count -ne 3) { throw 'Missing WCS bounding box.' }
        $kind = [string]$entity.ObjectName
        [ordered]@{selection_index=$i; handle=[string]$entity.Handle; object_type=$kind;
            properties=@{Layer=[string]$entity.Layer}; geometry=(Read-EntityGeometry $entity $kind);
            bounding_box=@{coordinate_system='WCS'; minimum=[double[]]$minimum; maximum=[double[]]$maximum}}
    }
)
$again = Get-CadReadDocument $application $connection.ProgId
$null = Confirm-CadReadIdentity $again.Context $SourcePath $false
$lastState = Read-ModelSpaceState $again.Document
$lastSelection = $again.Document.PickfirstSelectionSet
if ($again.Context.pickfirst_count.value -ne $count -or $lastState.insertion_units_code -ne $state.insertion_units_code) {
    throw 'CAD selection or units changed during Pickfirst read.'
}
for ($i=0; $i -lt $count; $i++) {
    if ($lastSelection.Item($i).Handle -ne $objects[$i].handle) { throw 'Pickfirst handles changed during read.' }
}
$snapshot = [ordered]@{
    success=$true; status=$(if ($count) {'SELECTED'} else {'EMPTY_SELECTION'});
    observed_at_utc=$observed; selection_source='PickfirstSelectionSet'; selection_scope='top-level selected entities';
    selection_count=$count; returned_count=$objects.Count; truncated=$false; objects=$objects;
    document=@{path=$proof.actual_source_path}; context=$state
}
$output = [IO.Path]::GetFullPath($OutputPath)
$temp = Join-Path ([IO.Path]::GetDirectoryName($output)) ('.selection-' + [guid]::NewGuid().ToString('N') + '.tmp')
try {
    [IO.File]::WriteAllText($temp, ($snapshot | ConvertTo-Json -Depth 12), [Text.UTF8Encoding]::new($false))
    [IO.File]::Move($temp, $output)
} finally {
    if ([IO.File]::Exists($temp)) { [IO.File]::Delete($temp) }
}
