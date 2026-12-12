const {chromium}=require('playwright-core');
const assert=require('node:assert/strict');
const fs=require('node:fs'), http=require('node:http'), path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'../../FrontEnd/js/anti_cheat.js'));
(async()=>{
    const requests=[];
    const server=http.createServer((req,res)=>{
        requests.push(req.url);
        if(req.url==='/guard.js'){
            res.setHeader('Content-Type','text/javascript; charset=utf-8');
            return res.end(source);
        }
        res.setHeader('Content-Type','text/html; charset=utf-8');
        return res.end('<input id="answer"><script src="/guard.js" defer></script>');
    });
    await new Promise(r=>server.listen(0,'127.0.0.1',r));
    try {
        const base='http://127.0.0.1:'+server.address().port;
        const browser=await chromium.launch({executablePath:process.env.CHROMIUM_PATH,args:['--no-sandbox','--disable-dev-shm-usage']});
        try{
            const page=await browser.newPage();
            for(const route of ['/','/lobby','/categories']){
                await page.goto(base+route);
                await page.locator('#answer').focus();
                await page.keyboard.press('F12');
                await page.getByRole('status').filter({hasText:'أدوات المطوّر'}).waitFor();
                await page.keyboard.press('Control+u');
                await page.getByRole('status').filter({hasText:'عرض مصدر الصفحة'}).waitFor();
                await page.keyboard.press('Control+o');
                await page.getByRole('status').filter({hasText:'فتح ملف'}).waitFor();
                await page.keyboard.press('Control+p');
                await page.getByRole('status').filter({hasText:'طباعة الصفحة'}).waitFor();
                assert.equal(new URL(page.url()).pathname,route);
                console.log('PASS visible fallback warning:',route);
            }
            await page.goto(base+'/games/bank?solo=1');
            await page.locator('#answer').focus();
            await page.keyboard.press('F12');
            assert.equal(await page.getByRole('status').count(),0);
            assert.ok(!requests.some(x=>x.startsWith('/auth/')));
            console.log('PASS training remains unaffected; anonymous warnings never report an account');
        }finally{await browser.close();}
    }finally{await new Promise(r=>server.close(r));}
})().catch(e=>{console.error(e);process.exitCode=1;});
