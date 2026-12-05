// Package the Windows installer into release/.  The Release workflow tests the installer before it publishes it.
import { build, Platform } from "electron-builder";

await build({ targets: Platform.WINDOWS.createTarget("nsis"), publish: "never" });
