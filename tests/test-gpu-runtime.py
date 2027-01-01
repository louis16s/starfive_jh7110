#!/usr/bin/env python3
"""Execute maintainer scripts and graphics probes against isolated fixtures."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class Runtime(unittest.TestCase):
    def test_gpu_packaging_removes_legacy_loader_and_launcher(self):
        script = (ROOT / 'scripts/build-gpu-package.sh').read_text()
        self.assertIn('libvulkan-1.so', script)
        self.assertIn('libOpenCL.so*', script)
        self.assertIn('ocl-icd-libopencl1', script)
        self.assertIn('rm -f "$stage_dir/etc/init.d/rc.pvr"', script)

    def test_rootfs_asserts_graphics_runtime(self):
        # Both the private Xorg runtime and the system Mesa fallback must be
        # usable. The vendor archive alone does not provide EGL.
        script = (ROOT / 'scripts/build-rootfs.sh').read_text()
        for library in ('libEGL.so.1', 'libEGL_mesa.so.0', 'libGLX_mesa.so.0',
                        'libGLESv2.so.2', 'libgbm.so.1', 'libvulkan.so.1',
                        'dri/swrast_dri.so', 'dri/kms_swrast_dri.so'):
            self.assertIn(library, script)
        self.assertIn('libOpenCL.so.1', script)
        self.assertIn('clIcdGetPlatformIDsKHR', script)
        self.assertIn('/etc/vulkan/icd.d/icdconf.json', script)
        self.assertIn('/usr/lib/libVK_IMG.so', script)
        self.assertIn('/opt/jh7110/pvr/bin/egl-check', script)
        self.assertIn('__driDriverGetExtensions_pvr', script)
        self.assertIn('__driDriverGetExtensions_starfive', script)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.env = dict(os.environ, PATH=f'{self.bin}:/usr/bin:/bin', DISPLAY=':0')
        self.env.pop('DESTDIR', None)

    def write(self, path, data):
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(data)
        return p

    def command(self, name, body):
        p = self.write('bin/' + name, '#!/bin/sh\n' + body + '\n')
        p.chmod(0o755)

    def run_script(self, source, replacements=(), args=()):
        text = (ROOT / source).read_text()
        for old, new in replacements:
            text = text.replace(old, new)
        return subprocess.run(['bash', '-c', text, source, *args],
                              env=self.env, text=True, capture_output=True)

    def gpu(self, *args):
        return self.run_script('rootfs/overlay/usr/bin/jh7110-gpu',
                               [(prefix, str(self.root) + prefix)
                                for prefix in ('/usr/lib/', '/etc/', '/opt/')], args)

    def test_opencl_without_a_device_is_not_success(self):
        self.write('etc/OpenCL/vendors/IMG.icd', 'libPVROCL.so')
        self.write('usr/lib/libPVROCL.so', 'ELF')
        self.command('timeout', 'shift; exec "$@"')
        for sample in ('', 'Platform #0: PowerVR', 'Device #0: Portable CPU'):
            self.command('clinfo', 'echo "' + sample + '"')
            self.assertNotEqual(self.gpu('opencl').returncode, 0)
        self.command('clinfo', 'echo " |-- Device #0: PowerVR BXE-4-32"')
        result = self.gpu('opencl')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('BXE', result.stdout)
        result = self.gpu('opencl', 'printenv', 'OCL_ICD_VENDORS')
        self.assertEqual(result.stdout.strip(), str(self.root / 'etc/OpenCL/vendors/IMG.icd'))

    def test_gpu_overrides_are_local_to_one_program(self):
        self.write('etc/vulkan/icd.d/icdconf.json', '{}')
        self.write('usr/lib/libVK_IMG.so', 'ELF')
        result = self.gpu('vulkan', 'printenv', 'VK_DRIVER_FILES')
        self.assertEqual(result.stdout.strip(), str(self.root / 'etc/vulkan/icd.d/icdconf.json'))
        self.assertNotEqual(self.gpu('egl', 'true').returncode, 0)
        for item in ('libEGL.so.1', 'libGLESv2.so.2', 'libglapi.so.0',
                     'libgbm.so.1', 'dri/pvr_dri.so'):
            self.write('opt/jh7110/pvr/lib/' + item, 'ELF')
        self.env['LD_LIBRARY_PATH'] = '/custom'
        result = self.gpu('egl', 'printenv', 'LD_LIBRARY_PATH')
        self.assertEqual(result.stdout.strip(), str(self.root / 'opt/jh7110/pvr/lib') + ':/custom')
        self.assertEqual(self.gpu('egl', 'false').returncode, 1)
        self.assertEqual(self.gpu('egl', 'printf', '%s', 'a b').stdout, 'a b')

    def test_postinst_without_initrd(self):
        self.command('ldconfig', 'exit 0')
        self.command('update-initramfs', 'exit 77')
        result = self.run_script('packages/gpu/postinst',
                                 [('/boot/', str(self.root / 'boot') + '/')], ['configure'])
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_postinst_propagates_update_failure(self):
        self.command('ldconfig', 'exit 0')
        self.command('update-initramfs', 'exit 77')
        self.write('boot/initrd.img-test', 'initrd')
        result = self.run_script('packages/gpu/postinst',
                                 [('/boot/', str(self.root / 'boot') + '/')], ['configure'])
        self.assertEqual(result.returncode, 77)

    def test_hook_prereqs_needs_no_files_or_destination(self):
        result = self.run_script('packages/gpu/initramfs-hook', args=['prereqs'])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, '')

    def test_hook_refuses_missing_destination(self):
        result = self.run_script('packages/gpu/initramfs-hook')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('destination is required', result.stderr)

    def graphics(self, renderer='PowerVR Rogue', connected=True, firmware=True,
                 vulkan_renderer=None, drop=(), failing=(), renderers=None, args=()):
        (self.root / 'sys/module/pvrsrvkm').mkdir(parents=True)
        for name in ['rgx.fw.36.50.54.182', 'rgx.sh.36.50.54.182']:
            if firmware or name.startswith('rgx.fw'):
                self.write('lib/firmware/' + name, 'firmware')
        self.write('usr/lib/libVK_IMG.so', 'ELF')
        self.write('etc/vulkan/icd.d/icdconf.json', '{}')
        self.write('dev/dri/card0', '')
        self.write('dev/dri/renderD128', '')
        if connected:
            for field, data in [('status', 'connected'), ('enabled', 'enabled'), ('modes', '1920x1080')]:
                self.write('sys/class/drm/card0-HDMI-A-1/' + field, data)
        # No matching dmesg lines must not terminate the diagnostic early.
        self.command('dmesg', 'echo "unrelated kernel message"')
        self.command('timeout', 'shift; exec "$@"')
        # The Vulkan probe runs through env, which has to drop the VAR=value
        # arguments before exec'ing the real command.
        self.command('env', 'while [ $# -gt 0 ]; do case $1 in *=*) shift ;; *) break ;; esac; done; exec "$@"')
        for command in ['vulkaninfo', 'glxinfo', 'eglinfo']:
            rendered = (renderers or {}).get(command)
            if rendered is None:
                rendered = vulkan_renderer if command == 'vulkaninfo' and vulkan_renderer else renderer
                field = "deviceName =" if command == "vulkaninfo" else "OpenGL renderer string:"
                rendered = f"{field} {rendered}"
            body = f'echo "{rendered}"'
            if command in failing:
                # eglinfo -B exits 2 on this image while still printing a full
                # renderer report, so the stubs have to be able to do both.
                body += '\nexit 2'
            self.command(command, body)
        for command in ['drm_info', 'xrandr']:
            self.command(command, 'echo OK')
        # Simulate a tool the image did not ship, after the stubs exist.
        for command in drop:
            (self.bin / command).unlink()
        # Longest prefix first prevents replacing /lib inside /usr/lib twice.
        replacements = [(p, str(self.root) + p) for p in ['/sys/', '/dev/', '/etc/', '/opt/', '/run/']]
        text = (ROOT / 'rootfs/overlay/usr/bin/jh7110-test-graphics').read_text()
        import re
        text = re.sub(r'(?<![\w/])(/usr/lib/|/lib/)', lambda m: str(self.root) + m[0], text)
        for old, new in replacements:
            text = text.replace(old, new)
        # Keep a developer's actual Vulkan tools out of these simulated probes.
        for utility in ('uname', 'grep', 'ls', 'tail', 'cat', 'find'):
            (self.bin / utility).symlink_to(shutil.which(utility))
        return subprocess.run([shutil.which('bash'), '-c', text, 'graphics', *args],
                              env=dict(self.env, PATH=str(self.bin)), text=True, capture_output=True)

    def test_hardware_fixture_reaches_summary(self):
        result = self.graphics()
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn('诊断失败计数: 0', result.stdout)

    def test_loader_messages_are_not_renderers(self):
        result = self.graphics(renderers={
            "vulkaninfo": "driverName = PowerVR Rogue",
            "glxinfo": "PowerVR failed to initialize",
        })
        self.assertIn("FAIL Vulkan", result.stdout)
        self.assertIn("FAIL OpenGL", result.stdout)

    def test_software_renderer_fails(self):
        result = self.graphics(renderer='llvmpipe')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('FAIL Vulkan', result.stdout)

    def test_unidentified_renderer_fails(self):
        result = self.graphics(renderer='enumeration succeeded')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('FAIL OpenGL', result.stdout)

    def test_missing_hdmi_fails(self):
        result = self.graphics(connected=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('FAIL HDMI', result.stdout)

    def test_partial_firmware_fails(self):
        result = self.graphics(firmware=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('firmware is missing', result.stdout)

    def test_x11_software_renderer_is_a_warning(self):
        # The application renderer is independent of Xorg's glamor context.
        self.write('run/jh7110-xorg/status', 'PowerVR glamor (/dev/dri/card1) PowerVR BXE-4-32')
        result = self.graphics(renderer='llvmpipe', vulkan_renderer='PowerVR Rogue')
        self.assertIn('PASS LightDM Xorg', result.stdout)
        self.assertIn('PASS Vulkan', result.stdout)
        self.assertIn('WARN OpenGL', result.stdout)
        self.assertNotIn('FAIL OpenGL', result.stdout)
        self.assertIn('诊断失败计数: 0', result.stdout)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_eglinfo_nonzero_exit_with_a_software_renderer_is_a_warning(self):
        # The board's eglinfo -B prints a full llvmpipe report and then exits 2:
        # with AccelMethod none there is no DRI2 screen to attach to, so the
        # non-zero status is part of the designed path rather than a defect.
        # Judging GL/EGL by the exit code alone failed the whole diagnostic on a
        # healthy board, and no test caught it because every stub exited 0.
        self.write('run/jh7110-xorg/status', 'software (GBM draw failed)')
        result = self.graphics(renderer='llvmpipe', vulkan_renderer='PowerVR Rogue',
                               failing=['eglinfo'])
        self.assertIn('WARN LightDM Xorg', result.stdout)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('PASS Vulkan', result.stdout)
        self.assertIn('WARN EGL', result.stdout)
        self.assertNotIn('FAIL EGL', result.stdout)
        self.assertIn('诊断失败计数: 0', result.stdout)

    def test_eglinfo_nonzero_exit_without_a_renderer_still_fails(self):
        # The exit code stays meaningful when the tool named no renderer at all:
        # a GL/EGL probe that fails without evidence is still a broken stack.
        result = self.graphics(renderers={'eglinfo': 'unexpected error'},
                               failing=['eglinfo'])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('FAIL EGL: 命令失败', result.stdout)

    def test_missing_display_does_not_fail_the_run(self):
        # Serial or SSH sessions have no DISPLAY; that is an untestable path,
        # not a hardware defect.
        self.env.pop('DISPLAY')
        result = self.graphics()
        self.assertIn('WARN: 未设置 DISPLAY', result.stdout)
        self.assertIn('诊断失败计数: 0', result.stdout)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_headless_skips_x11_and_hdmi_but_requires_a_gpu(self):
        result = self.graphics(connected=False, args=('--headless',), failing=['glxinfo', 'eglinfo'])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('SKIP HDMI', result.stdout)
        self.assertIn('PASS Vulkan', result.stdout)
        self.assertNotIn('PASS EGL', result.stdout)

    def test_headless_rejects_a_software_device(self):
        result = self.graphics(connected=False, args=('--headless',), vulkan_renderer='llvmpipe')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('FAIL Vulkan', result.stdout)

    def test_debian_eglinfo_profile_format(self):
        result = self.graphics(renderers={'eglinfo': 'OpenGL ES profile renderer: llvmpipe (LLVM 19)'})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('WARN EGL', result.stdout)

    def test_missing_vulkaninfo_reports_the_command(self):
        # probe() runs the Vulkan check through env; it must look past the
        # wrapper and the VAR=value arguments when it decides what is missing.
        result = self.graphics(drop=['vulkaninfo'])
        self.assertIn('FAIL Vulkan: 未安装 vulkaninfo', result.stdout)
        self.assertNotEqual(result.returncode, 0)


if __name__ == '__main__':
    unittest.main()
