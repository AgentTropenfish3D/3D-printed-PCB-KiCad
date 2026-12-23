# 3D-printed-PCB-KiCad
A KiCad plugin that generates 3D-printable .STEP files for your PCBs—no manual exporting or trace extrusion required. Just print it and apply copper tape.


If you want to use this Plugin look at the right and click on the release tab and download the "pcb3d_kicad_install.zip".
Now open up your KiCad and click on "Plugin and Content Mangager" and then "Install from File..." and sellect the downloadet "pcb3d_kicad_install.zip".
When you open up your PCB Editor in the top right should be a new button. If you click on it, it will open a new windows here you can export your PCB .step files.

Settings I recomment:
  Design:
    -all parts should be on: B.Cu
    -all traces and pads on: F.Cu
    -THT holes: 2mm Pad diameter
    -THT holes: 1.2mm Hole diameter
    -Traces: 1.5mm

  Slicer settings:
    -Nozzle: 0.2mm
    -Layer hight: 0.1mm
    -Wall generator: Arachne
    -Infill: 100%



Some inspiration:

  https://www.youtube.com/shorts/O7aimMbIAvA
  
  https://www.youtube.com/watch?v=UgCfs-9DiN8&t=370s
