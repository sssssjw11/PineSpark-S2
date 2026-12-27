package io.pine.dive;

import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.drawable.BitmapDrawable;
import android.view.View;
import android.view.accessibility.AccessibilityNodeInfo;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.security.KeyStore;
import java.util.*;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.BooleanSupplier;
import org.junit.*;
import org.json.JSONObject;
import org.junit.runner.RunWith;
import org.robolectric.*;
import org.robolectric.annotation.*;
import org.robolectric.android.controller.*;
import org.robolectric.shadows.ShadowSettings;
import org.robolectric.shadows.ShadowWindowManagerImpl;
import org.robolectric.shadow.api.Shadow;
import static org.junit.Assert.*;
import static org.robolectric.Shadows.shadowOf;

/**
 * Only with an explicit PINE_TEST_BOARD. Uses the real Main, Link, Pairing.render, Wayfinder,
 * and Maix board. A test identity, synthetic controls and camera fixtures stand in for personal data.
 */
@RunWith(RobolectricTestRunner.class)
@Config(sdk={30,35},qualifiers="zh-rCN-w393dp-h852dp-port-xhdpi",shadows={ServiceTest.Source.class})
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@ConscryptMode(ConscryptMode.Mode.ON)
public class BoardTest {
    private final StringBuffer events=new StringBuffer();
    Process remote;
    Thread reader;
    OutputStream pipe;
    android.graphics.Rect tile,timerTile;
    KeyStore tempIdentity(char[] pass)throws Exception{
        Path dir=Files.createTempDirectory("pinedive-test");
        Path p=dir.resolve("probe.p12");
        try{
            String keytool=Paths.get(System.getProperty("java.home"),"bin",File.separatorChar=='\\'?"keytool.exe":"keytool").toString();
            Process gen=new ProcessBuilder(keytool,"-genkeypair","-keyalg","RSA","-keysize","2048",
                    "-alias","pine","-storetype","PKCS12","-keystore",p.toString(),"-storepass",new String(pass),
                    "-dname","CN=Test only","-validity","1","-noprompt").redirectErrorStream(true).start();
            assertTrue(gen.waitFor(14,TimeUnit.SECONDS));assertEquals(0,gen.exitValue());
            KeyStore ks=KeyStore.getInstance("PKCS12");
            try(InputStream input=Files.newInputStream(p)){ks.load(input,pass);}
            return ks;
        }finally{Files.deleteIfExists(p);Files.deleteIfExists(dir);}
    }
    void await(String action,BooleanSupplier condition)throws Exception{
        for(int i=0;i<1370;i++){
            ServiceTest.idle(26);
            if(condition.getAsBoolean())return;
            if(remote!=null&&!remote.isAlive())break;
            Thread.sleep(21);
        }
        if(remote!=null&&!remote.isAlive())reader.join(1000);
        fail("Did not observe "+action+". "+events);
    }
    void startBoard(String lan,String board,String key,String app,Bitmap qr)throws Exception{
        ByteArrayOutputStream data=new ByteArrayOutputStream();
        assertTrue(qr.compress(Bitmap.CompressFormat.PNG,100,data));
        assertTrue(app.equals("/maixapp/apps/pinespark_live")||app.equals("/tmp/pd_live_02qa"));
        String model="1".equals(System.getenv("PINE_TEST_MODEL"))&&android.os.Build.VERSION.SDK_INT==35?"True":"False";
        byte[] config=("WITH_MODEL="+model+"\nPROOF='"+Base64.getEncoder().encodeToString(data.toByteArray())+"'\n").getBytes(StandardCharsets.UTF_8);
        byte[] program=Files.readAllBytes(Paths.get("board.py"));
        String command="cd "+app+" && python3 -u -c 'import sys;exec(sys.stdin.buffer.read("+(config.length+program.length)+"))'";
        remote=new ProcessBuilder("ssh","-o","BatchMode=yes","-o","StrictHostKeyChecking=yes",
                "-o","ConnectTimeout=6","-b",lan,"-i",key,board,command).redirectErrorStream(true).start();
        reader=new Thread(()->{
            try(BufferedReader lines=new BufferedReader(new InputStreamReader(remote.getInputStream(),StandardCharsets.UTF_8))){
                String s;
                while((s=lines.readLine())!=null){
                    if(s.startsWith("PD-TEST ")||s.matches("^[A-Za-z.]+(Error|Exception):?[^']{0,70}")){
                        events.append(s).append("\n");
                    }
                }
            }catch(IOException ignored){}
        },"probe-progress");
        reader.setDaemon(true);reader.start();
        pipe=remote.getOutputStream();
        pipe.write(config);pipe.write(program);pipe.flush();
    }
    List<View> overlays(Main m){
        ShadowWindowManagerImpl wm=Shadow.extract(m.getWindowManager());
        ArrayList<View> result=new ArrayList<>();
        for(View v:wm.getViews())if((v instanceof Pointer.Anchor||v instanceof Pointer.Ring)&&v.getVisibility()==View.VISIBLE)result.add(v);
        return result;
    }
    void verifyPointer(ActivityController<Main> screen,Bitmap background,boolean local)throws Exception{
        ShadowSettings.setCanDrawOverlays(true);Main m=screen.get();
        if(local){
            Optics.localOffer(m);
            org.robolectric.shadows.ShadowAlertDialog.getLatestAlertDialog().getButton(android.app.AlertDialog.BUTTON_POSITIVE).performClick();
            ServiceTest.idle(150);
            assertTrue(m.optics.localOnly);
        }else Optics.begin(m,"我要打开小票分账",true);
        screen.pause();
        await("four corners",()->overlays(m).size()==4);
        Bitmap fixture=background.copy(Bitmap.Config.ARGB_8888,true);
        PointerTest.drawWindows(new Canvas(fixture),overlays(m));
        ByteArrayOutputStream data=new ByteArrayOutputStream();
        fixture.compress(Bitmap.CompressFormat.PNG,100,data);
        pipe.write(Base64.getEncoder().encode(data.toByteArray()));pipe.write(10);pipe.flush();
        await("live ring",()->overlays(m).size()==1&&overlays(m).get(0) instanceof Pointer.Ring);
        Pointer.Ring ring=(Pointer.Ring)overlays(m).get(0);
        int[] at=new int[2];ring.getLocationOnScreen(at);
        int x=at[0]+ring.cx,y=at[1]+ring.cy;
        android.graphics.Rect wanted=local?timerTile:tile;
        assertTrue("off the requested Android tile "+x+"/"+y+" actual tile "+wanted,wanted.contains(x,y));
        assertTrue(m.beat.getText().toString().contains(local?"手动指出":"小票分账"));
        PointerTest.drawWindows(new Canvas(background),overlays(m));
        boolean model=!local&&"1".equals(System.getenv("PINE_TEST_MODEL"))&&android.os.Build.VERSION.SDK_INT==35;
        PointerTest.save(background,local?"live-coach":model?"live-model":"live-fixture");
        System.out.println("Actual Android marker center on synthetic tile "+x+","+y+" model="+model+" local="+local);
        pipe.write("checked\n".getBytes(StandardCharsets.UTF_8));pipe.flush();
        await("board pointer stop",()->"stopped".equals(m.phase));
        assertTrue(overlays(m).isEmpty());
        screen.resume();ShadowSettings.setCanDrawOverlays(false);
    }
    private void sample(Main m,String name)throws Exception{
        m.edit(name.equals("timer")?"看看包装，帮我定时":"看看海报，加入日程");m.previewRequest();
        assertEquals("capture",m.phase);
        assertEquals(name,m.shot.type.code);
        pipe.write(Base64.getEncoder().encode(Files.readAllBytes(Paths.get("../sample-"+name+".png"))));
        pipe.write(10);pipe.flush();
        await(name+" preview",()->events.indexOf("PD-TEST pass "+name+"-draft")>=0);
        assertEquals("review",m.phase);
        if(name.equals("timer")){
            assertEquals(480,m.plan.amount);m.edit("再少两分钟");m.previewRequest();
            assertEquals(360,m.plan.amount);
        }else{
            assertEquals("2027-05-23 14:00",m.plan.value);
            assertTrue(m.plan.title.contains("创客分享会"));
            m.edit("提前半小时");m.previewRequest();
            assertEquals("2027-05-23 13:30",m.plan.value);
            assertTrue(m.plan.title.contains("创客分享会"));
        }
        System.out.println("Confirmed synthetic "+name+" and correction");
        pipe.write("checked\n".getBytes(StandardCharsets.UTF_8));pipe.flush();
        await(name+" stop",()->events.indexOf("PD-TEST pass "+name+"-stop")>=0);
    }
    @Test public void deviceRoundTrip()throws Exception{
        String board=System.getenv("PINE_TEST_BOARD");
        Assume.assumeTrue(board!=null&&!board.isEmpty());
        String lan=System.getenv("PINE_TEST_LAN"), key=System.getenv("PINE_TEST_KEY");
        String app=System.getenv("PINE_TEST_APP");
        if(app==null||app.isEmpty())app="/maixapp/apps/pinespark_live";
        assertNotNull(lan);assertNotNull(key);assertTrue(board.matches("[A-Za-z0-9_]+@[0-9.]+"));
        char[] pass=UUID.randomUUID().toString().toCharArray();
        KeyStore identity=tempIdentity(pass);
        try(ActivityController<Main> screen=Robolectric.buildActivity(Main.class).setup()){
            Main m=screen.get();
            Bitmap home=Bitmap.createBitmap(786,1704,Bitmap.Config.ARGB_8888);
            m.getWindow().getDecorView().draw(new Canvas(home));
            View target=InteractionTest.find(m.body,"小票分账");
            while(!target.isClickable())target=(View)target.getParent();
            tile=new android.graphics.Rect();
            assertTrue(target.getGlobalVisibleRect(tile));
            target=InteractionTest.find(m.body,"包装计时");
            while(!target.isClickable())target=(View)target.getParent();
            timerTile=new android.graphics.Rect();
            assertTrue(target.getGlobalVisibleRect(timerTile));
            ServiceController<Wayfinder> service=Robolectric.buildService(Wayfinder.class).create();
            try{
                service.get().onServiceConnected();
                m.showPairing(()->identity,pass,lan);
                await("QR preview",()->m.codeView.getDrawable()!=null||m.link==null);
                assertNotNull(m.tip.getText().toString(),m.codeView.getDrawable());
                Bitmap qr=((BitmapDrawable)m.codeView.getDrawable()).getBitmap();
                startBoard(lan,board,key,app,qr);
                await("pair",()->m.paired||m.link==null);
                assertTrue(m.tip.getText()+" "+events,m.paired);assertFalse(m.pairing.isShowing());
                await("idle response",()->events.indexOf("PD-TEST pass qr-tls")>=0);
                m.edit("看这张小票，四个人分");m.previewRequest();assertEquals("capture",m.phase);
                pipe.write(Base64.getEncoder().encode(Files.readAllBytes(Paths.get("../test-receipt.jpg"))));
                pipe.write(10);pipe.flush();
                await("bill preview",()->"review".equals(m.phase));assertEquals("268÷4",m.plan.value);
                assertNull(m.codeView.getDrawable());assertFalse(m.acting);
                m.mode2.performClick();m.startPad();
                await("board pause",()->"paused".equals(m.phase));
                await("board stop",()->"stopped".equals(m.phase));assertFalse(m.acting);
                AtomicInteger clicks=new AtomicInteger();
                ServiceTest.Source.root=JourneyTest.tree("休眠",clicks,false);
                m.edit("屏幕老是自己黑");m.previewRequest();
                assertFalse(m.remoteOffer);m.boardPermit.performClick();m.launchRoute(m.topic,true);
                screen.pause();
                await("board confirmed one menu",()->clicks.get()==1);
                AccessibilityNodeInfo options=JourneyTest.node("FrameLayout",null,0,1500);
                shadowOf(options).addChild(JourneyTest.node("TextView","休眠",50,120));
                shadowOf(options).addChild(JourneyTest.node("RadioButton","30 秒",350,420));
                shadowOf(options).addChild(JourneyTest.node("RadioButton","5 分钟",510,590));
                ServiceTest.Source.root=options;
                await("choice offer",()->m.routeAdvice!=null&&m.routeAdvice.mode==Journey.Mode.MANUAL);
                await("board route stop",()->!m.acting);assertEquals("stopped",m.phase);
                assertEquals(1,clicks.get());
                screen.resume();
                verifyPointer(screen,home.copy(Bitmap.Config.ARGB_8888,true),false);
                await("board observed stop",()->events.indexOf("PD-TEST pass pointer-stop")>=0);
                verifyPointer(screen,home,true);
                await("board observed coaching stop",()->events.indexOf("PD-TEST pass coach-stop")>=0);
                LensCheck.begin(m);
                for(int number=1;number<=3;number++){
                    final int round=number;
                    await("request target "+number,()->events.indexOf("PD-TEST pass target-"+round)>=0);
                    ByteArrayOutputStream display=new ByteArrayOutputStream();
                    LensTest.screen(m).compress(Bitmap.CompressFormat.PNG,100,display);
                    pipe.write(Base64.getEncoder().encode(display.toByteArray()));pipe.write(10);pipe.flush();
                    await("test result "+number,()->events.indexOf("PD-TEST pass error-"+round)>=0);
                    assertTrue(new JSONObject(m.command(new JSONObject().put("op","poll"))).getInt("errorTenths")<=25);
                    if(number==1)PointerTest.save(LensTest.screen(m),"dot-live");
                    pipe.write("checked\n".getBytes(StandardCharsets.UTF_8));pipe.flush();
                }
                await("board stopped local check",()->events.indexOf("PD-TEST pass local-stop")>=0);
                assertNull(m.lens);
                if("1".equals(System.getenv("PINE_TEST_MODEL"))&&android.os.Build.VERSION.SDK_INT==35){
                    m.edit("这副无线耳机怎么才能让手机发现呢");m.previewRequest();assertNotNull(m.finder);m.finder.begin();
                    await("settings suggestion",()->"review".equals(m.phase));
                    assertNotNull(InteractionTest.find(m.body,"蓝牙设置"));
                    await("clear suggestion",()->"stopped".equals(m.phase));
                    await("clear acknowledged",()->events.indexOf("PD-TEST pass menu-stop")>=0);
                    sample(m,"timer");sample(m,"event");
                }
                await("board completed",()->!remote.isAlive());
                reader.join(2000);
                assertEquals(events.toString(),0,remote.exitValue());
                assertTrue(events.toString(),events.toString().contains("PD-TEST passed"));
                System.out.println(events.toString());
            }finally{
                if(pipe!=null)try{pipe.close();}catch(IOException ignored){}
                if(remote!=null&&remote.isAlive())remote.destroyForcibly();
                service.destroy();
            }
        }
    }
}
