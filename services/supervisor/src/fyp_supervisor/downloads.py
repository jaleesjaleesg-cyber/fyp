"""Common source-asset errors and HTTPS redirect policy. No application runtime."""
import urllib.request,urllib.error
class InstallError(Exception):pass
class Cancelled(Exception):pass
class _HttpsOnlyRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        if not newurl.startswith('https://'):raise urllib.error.URLError('Refusing non-HTTPS redirect')
        return super().redirect_request(req,fp,code,msg,headers,newurl)
