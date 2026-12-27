package io.pine.dive;

import android.app.PendingIntent;
import android.app.StatusBarManager;
import android.content.*;
import android.graphics.drawable.Icon;
import android.os.*;
import android.service.quicksettings.*;
import android.widget.Toast;
import java.util.UUID;

/** User-added Quick Settings entry. The exported launcher alone cannot trigger voice input. */
public final class AskTile extends TileService {
    private static final String REQUEST="io.pine.dive.ASK";
    private static String pending;
    private static long validUntil;
    private static final String MANUAL="下拉手机的快捷设置，点编辑，把「松手说话」拖进常用区域。";

    static synchronized Intent request(Context ctx){
        pending=UUID.randomUUID().toString();
        validUntil=SystemClock.elapsedRealtime()+6500;
        return new Intent(ctx,Main.class).setAction(REQUEST).putExtra("gesture",pending)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK|Intent.FLAG_ACTIVITY_SINGLE_TOP|Intent.FLAG_ACTIVITY_CLEAR_TOP);
    }
    static synchronized boolean take(Intent i){
        if(i==null||!REQUEST.equals(i.getAction())||pending==null)return false;
        if(SystemClock.elapsedRealtime()>validUntil){pending=null;return false;}
        try{if(!pending.equals(i.getStringExtra("gesture")))return false;}
        catch(RuntimeException bad){return false;}
        pending=null;return true;
    }
    static void add(Main host){
        if(Build.VERSION.SDK_INT<33){instructions(host);return;}
        try{
            host.getSystemService(StatusBarManager.class).requestAddTileService(
                    new ComponentName(host,AskTile.class),"松手说话",Icon.createWithResource(host,R.drawable.tile),
                    host.getMainExecutor(),result->{
                        if(host.dead)return;
                        if(result==StatusBarManager.TILE_ADD_REQUEST_RESULT_TILE_ADDED||
                                result==StatusBarManager.TILE_ADD_REQUEST_RESULT_TILE_ALREADY_ADDED){
                            host.announce("下拉快捷设置，点「松手说话」就可以说出任务。");
                        }else if(result!=StatusBarManager.TILE_ADD_REQUEST_RESULT_TILE_NOT_ADDED)instructions(host);
                    });
        }catch(RuntimeException e){instructions(host);}
    }
    static void instructions(Main m){
        new android.app.AlertDialog.Builder(m).setTitle("添加「松手说话」")
                .setMessage(MANUAL+"\n\n点它才会打开手机语音输入。请先解锁手机。")
                .setPositiveButton("知道了",null).show();
    }
    @Override public void onStartListening(){
        super.onStartListening();
        Tile t=getQsTile();
        if(t!=null){
            t.setState(Tile.STATE_INACTIVE);
            t.setLabel("松手说话");
            if(Build.VERSION.SDK_INT>=29)t.setSubtitle("说出任务");
            t.updateTile();
        }
    }
    @Override public void onClick(){
        super.onClick();
        if(isLocked())unlockAndRun(this::open);else open();
    }
    @SuppressWarnings("deprecation")
    private void open(){
        try{
            Intent i=request(this);
            if(Build.VERSION.SDK_INT>=34){
                PendingIntent ticket=PendingIntent.getActivity(this,51,i,
                        PendingIntent.FLAG_ONE_SHOT|PendingIntent.FLAG_IMMUTABLE|PendingIntent.FLAG_CANCEL_CURRENT);
                startActivityAndCollapse(ticket);
            }else startActivityAndCollapse(i);
        }catch(RuntimeException ex){
            synchronized(AskTile.class){pending=null;}
            Toast.makeText(this,"未能打开，请从桌面进入松手",Toast.LENGTH_SHORT).show();
        }
    }
}
