# Internal read-only identity collection/validation shared by the fixed reader.
function Connect-ActiveAutoCAD {
 if(-not ('DwgCadActiveObject' -as [type])) {
  Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class DwgCadActiveObject {
 [DllImport("ole32.dll", CharSet=CharSet.Unicode, PreserveSig=false)] private static extern void CLSIDFromProgID(string name,out Guid id);
 [DllImport("oleaut32.dll", PreserveSig=false)] private static extern void GetActiveObject(ref Guid id,IntPtr reserved,[MarshalAs(UnmanagedType.IUnknown)]out object app);
 public static object Connect(string progid) {
  Guid id; object app;
  CLSIDFromProgID(progid,out id);
  GetActiveObject(ref id,IntPtr.Zero,out app);
  return app;
 }
}
'@
 }
 $failures=@()
 foreach($progid in @('AutoCAD.Application.25.1','AutoCAD.Application.25.0')) {
  try {return @{Application=[DwgCadActiveObject]::Connect($progid);ProgId=$progid}}
  catch {$failures+= "$progid ($($_.Exception.Message))"}
 }
 throw ('No running AutoCAD 2026 or 2025 instance found. '+($failures -join ' | '))
}

function Read-CadIdentityValue([scriptblock]$Read) {
 try {
  $value=& $Read
  return [ordered]@{success=$true;type=$(if($null -eq $value){$null}else{$value.GetType().FullName});value=$value}
 }catch{return [ordered]@{success=$false;error=$_.Exception.Message;hresult=$_.Exception.HResult}}
}
function Get-CadReadDocument([object]$Application,[string]$ProgId) {
 $context=[ordered]@{schema='dwg-cad-reader-identity-v1';observed_at_utc=[DateTime]::UtcNow.ToString('o');
  apartment=[Threading.Thread]::CurrentThread.GetApartmentState().ToString();progid=$ProgId;active_document_present=$false}
 $context.application_hwnd=Read-CadIdentityValue {$Application.HWND}
 $context.application_version=Read-CadIdentityValue {$Application.Version}
 $document=$null
 try {$document=$Application.ActiveDocument;$context.active_document_present=$null -ne $document}
 catch {$context.active_document_error=$_.Exception.Message}
 if($null -ne $document) {
  $context.name=Read-CadIdentityValue {$document.Name}
  $context.full_name=Read-CadIdentityValue {$document.FullName}
  $context.dwgprefix=Read-CadIdentityValue {$document.GetVariable('DWGPREFIX')}
  $context.dwgname=Read-CadIdentityValue {$document.GetVariable('DWGNAME')}
  $context.dwgtitled=Read-CadIdentityValue {$document.GetVariable('DWGTITLED')}
  $context.pickfirst_count=Read-CadIdentityValue {$document.PickfirstSelectionSet.Count}
 }
 return @{Document=$document;Context=$context}
}
function Test-CadIdentityInteger([object]$Value) {
 return ($Value -is [byte] -or $Value -is [sbyte] -or $Value -is [int16] -or $Value -is [uint16] -or
  $Value -is [int32] -or $Value -is [uint32] -or $Value -is [int64] -or $Value -is [uint64])
}
function Confirm-CadReadIdentity([System.Collections.IDictionary]$Context,[string]$SourcePath,[bool]$RequireEmptySelection=$true) {
 if($Context.active_document_present -ne $true){throw 'ActiveDocument is missing or unreadable'}
 foreach($field in @('name','full_name','dwgprefix','dwgname','dwgtitled','pickfirst_count')) {
  if($null -eq $Context[$field] -or $Context[$field].success -ne $true){throw ('Identity read failed: '+$field)}
 }
 foreach($field in @('name','dwgprefix','dwgname')) {
  if($Context[$field].value -isnot [string] -or [string]::IsNullOrWhiteSpace($Context[$field].value)){throw ('Native named identity is missing: '+$field)}
 }
 if(-not(Test-CadIdentityInteger $Context.dwgtitled.value) -or $Context.dwgtitled.value -ne 1){throw 'Native DWGTITLED must prove a saved named drawing'}
 if($RequireEmptySelection -and (-not(Test-CadIdentityInteger $Context.pickfirst_count.value) -or $Context.pickfirst_count.value -ne 0)){throw 'Whole-model read requires a known integer zero Pickfirst count'}
 if(-not(Test-CadIdentityInteger $Context.pickfirst_count.value) -or $Context.pickfirst_count.value -lt 0){throw 'Whole-model read requires a known nonnegative integer Pickfirst count'}
 $prefix=$Context.dwgprefix.value;$name=$Context.dwgname.value
 if(-not [IO.Path]::IsPathFullyQualified($prefix) -or [IO.Path]::GetFileName($name) -cne $name){throw 'Native DWGPREFIX/DWGNAME do not form a full named path'}
 if(-not [string]::Equals($Context.name.value,$name,[StringComparison]::OrdinalIgnoreCase)){throw 'ActiveDocument.Name conflicts with native DWGNAME'}
 $actual=[IO.Path]::GetFullPath([IO.Path]::Combine($prefix,$name))
 $expected=[IO.Path]::GetFullPath($SourcePath)
 if(-not [string]::Equals($actual,$expected,[StringComparison]::OrdinalIgnoreCase)){throw 'Native active drawing differs from the bound source'}
 $full=$Context.full_name.value
 if($null -ne $full -and $full -isnot [string]){throw 'ActiveDocument.FullName has an invalid native type'}
 if(-not [string]::IsNullOrWhiteSpace($full)) {
  if(-not [IO.Path]::IsPathFullyQualified($full) -or -not [string]::Equals([IO.Path]::GetFullPath($full),$actual,[StringComparison]::OrdinalIgnoreCase)){
   throw 'Nonempty ActiveDocument.FullName conflicts with the verified native path'
  }
 }
 return @{actual_source_path=$actual;proof='same_active_document_native_named_path';full_name_empty=[string]::IsNullOrWhiteSpace($full)}
}
