# 3D-printed-PCB-KiCad

A KiCad plugin that generates 3D-printable `.STEP` files for your PCBs—no manual exporting or trace extrusion required. Just print it and apply copper tape.

## Installation & Usage

1. Look at the sidebar on the right, click on **Releases**, and download `pcb3d_kicad_install.zip`.
2. Open KiCad, go to **Plugin and Content Manager**, click **Install from File...**, and select the downloaded `pcb3d_kicad_install.zip`.
3. Open your PCB Editor—you should now see a new button in the top-right toolbar.
4. Click the button to open the export window and generate your `.STEP` files.

## Troubleshooting
If the icon does not show up in the PCB Editor try closing your KiCad completely and run this command in Powershell.

```powershell
$env:KICAD_ALLOC_CONSOLE="1"
$env:KICAD_ENABLE_WXTRACE="1"
$env:WXTRACE="KICAD_API"
& "$env:LOCALAPPDATA\Programs\KiCad\10.0\bin\kicad.exe"
```


## Recommended Settings

### KiCad Design
| Parameter | Setting |
| :--- | :--- |
| **Parts placement** | All parts on `B.Cu` |
| **Traces and pads** | All on `F.Cu` |
| **THT pad diameter** | `2 mm` |
| **THT hole diameter** | `1.2 mm` |
| **Trace width** | `1.5 mm` |

### Slicer Settings
| Parameter | Setting |
| :--- | :--- |
| **Nozzle** | `0.2 mm` |
| **Layer height** | `0.1 mm` |
| **Wall generator** | `Arachne` |
| **Infill** | `100%` |


## Some Inspiration

  https://www.youtube.com/shorts/O7aimMbIAvA
  
  https://www.youtube.com/watch?v=UgCfs-9DiN8&t=370s
