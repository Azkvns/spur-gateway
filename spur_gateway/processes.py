"""Owned child processes; Windows jobs kill the core if its supervisor crashes."""
import os
import subprocess


class CoreProcess:
    def __init__(self, arguments):
        self.job = None
        options = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}
        self.process = subprocess.Popen(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **options)
        if os.name == 'nt':
            import win32job
            import win32api
            import win32con
            try:
                self.job = win32job.CreateJobObject(None, None)
                limits = win32job.QueryInformationJobObject(self.job, win32job.JobObjectExtendedLimitInformation)
                limits['BasicLimitInformation']['LimitFlags'] = win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                win32job.SetInformationJobObject(self.job, win32job.JobObjectExtendedLimitInformation, limits)
                handle = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, self.process.pid)
                try:
                    win32job.AssignProcessToJobObject(self.job, handle)
                finally:
                    handle.Close()
            except BaseException:
                self.process.terminate()
                self.process.wait()
                if self.job:
                    self.job.Close()
                raise

    @property
    def pid(self):
        return self.process.pid

    def poll(self):
        return self.process.poll()

    def terminate(self):
        self.process.terminate()

    def kill(self):
        self.process.kill()

    def wait(self, timeout=None):
        result = self.process.wait(timeout=timeout)
        if self.job:
            self.job.Close()
            self.job = None
        return result
