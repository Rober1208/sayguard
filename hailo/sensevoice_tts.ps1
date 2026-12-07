param([string]$Out = 'D:\ugen-work\sv\tts\raw')
# The calibration and evaluation clips of hailo/build_sensevoice.py, from the offline Windows voices (no network):
#   zh: OneCore Hanhan, Yating, Zhiwei (zh-TW)
#   en: SAPI Zira (en-US), and OneCore Hanhan / Zhiwei reading English (a Taiwanese accent, like the people who will
#       speak to SayGuard)
# calib_* at rates 0.9 / 1.0 / 1.15, eval_* at 1.0. Sentences: sensevoice_sentences.json next to this file.
# Output: <Out>\<split>\<nn>_<voice>_<rate>.wav (the voices' own format); convert to 16 kHz mono 16-bit before use:
#   ffmpeg -i in.wav -ac 1 -ar 16000 -sample_fmt s16 out.wav
$ErrorActionPreference = 'Stop'
$S = Get-Content (Join-Path $PSScriptRoot 'sensevoice_sentences.json') -Raw -Encoding UTF8 | ConvertFrom-Json
Add-Type -AssemblyName System.Runtime.WindowsRuntime
Add-Type -AssemblyName System.Speech
$null = [Windows.Media.SpeechSynthesis.SpeechSynthesizer, Windows.Media.SpeechSynthesis, ContentType = WindowsRuntime]
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Invoke-Await($op, $type) { $t = $asTaskGeneric.MakeGenericMethod($type).Invoke($null, @($op)); $t.Wait(-1) | Out-Null; $t.Result }
$voices = @{}
foreach ($v in [Windows.Media.SpeechSynthesis.SpeechSynthesizer]::AllVoices) { $voices[$v.DisplayName] = $v }

function Save-OneCore($voice, $text, $rate, $path) {
  $s = New-Object Windows.Media.SpeechSynthesis.SpeechSynthesizer
  $s.Voice = $voices[$voice]
  $s.Options.SpeakingRate = $rate
  $st = Invoke-Await ($s.SynthesizeTextToStreamAsync($text)) ([Windows.Media.SpeechSynthesis.SpeechSynthesisStream])
  $net = [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($st)
  $fs = [System.IO.File]::Create($path); $net.CopyTo($fs); $fs.Close(); $net.Close(); $s.Dispose()
}
function Save-Sapi($voice, $text, $rate, $path) {
  $s = New-Object System.Speech.Synthesis.SpeechSynthesizer
  $s.SelectVoice($voice)
  $s.Rate = [int][math]::Round(($rate - 1.0) * 10)
  $s.SetOutputToWaveFile($path); $s.Speak($text); $s.SetOutputToNull(); $s.Dispose()
}

$plan = @(
  @{ split = 'calib_zh'; voices = @('O:Microsoft Hanhan', 'O:Microsoft Yating', 'O:Microsoft Zhiwei'); rates = @(0.9, 1.0, 1.15) },
  @{ split = 'calib_en'; voices = @('S:Microsoft Zira Desktop', 'O:Microsoft Hanhan', 'O:Microsoft Zhiwei'); rates = @(0.9, 1.0, 1.15) },
  @{ split = 'eval_zh';  voices = @('O:Microsoft Hanhan', 'O:Microsoft Yating', 'O:Microsoft Zhiwei'); rates = @(1.0) },
  @{ split = 'eval_en';  voices = @('S:Microsoft Zira Desktop', 'O:Microsoft Hanhan', 'O:Microsoft Zhiwei'); rates = @(1.0) }
)
$n = 0
foreach ($p in $plan) {
  $dir = Join-Path $Out $p.split
  New-Item -ItemType Directory -Force -Path $dir | Out-Null
  $i = 0
  foreach ($text in $S.($p.split)) {
    $i++
    foreach ($v in $p.voices) {
      $kind, $name = $v.Split(':', 2)
      foreach ($r in $p.rates) {
        $tag = ($name -replace 'Microsoft ', '' -replace ' Desktop', '').ToLower()
        $path = Join-Path $dir ('{0:D2}_{1}_{2}.wav' -f $i, $tag, ([int]($r * 100)))
        if (-not (Test-Path $path)) {
          if ($kind -eq 'O') { Save-OneCore $name $text $r $path } else { Save-Sapi $name $text $r $path }
        }
        $n++
      }
    }
  }
}
"clips: $n"
