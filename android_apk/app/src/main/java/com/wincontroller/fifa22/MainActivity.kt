package com.wincontroller.fifa22

import android.Manifest
import android.annotation.SuppressLint
import android.app.AlertDialog
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothManager
import android.bluetooth.BluetoothSocket
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.view.MotionEvent
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import org.json.JSONObject
import java.io.OutputStream
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.util.UUID
import java.util.concurrent.Executors

class MainActivity : AppCompatActivity() {

    private val executor = Executors.newSingleThreadExecutor()
    private val sppUuid: UUID = UUID.fromString("00001101-0000-1000-8000-00805F9B34FB")

    private var useBluetooth = false
    private var pcIp = "192.168.1.15"
    private var pcPin = ""
    private var preset = "classic"

    private var udpSocket: DatagramSocket? = null
    private var btSocket: BluetoothSocket? = null
    private var btOut: OutputStream? = null

    private lateinit var tvStatus: TextView
    private lateinit var btnPreset: Button
    private lateinit var btnB: Button
    private lateinit var btnX: Button

    @SuppressLint("ClickableViewAccessibility")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        tvStatus = findViewById(R.id.tvStatus)
        btnPreset = findViewById(R.id.btnPreset)
        btnB = findViewById(R.id.btnB)
        btnX = findViewById(R.id.btnX)

        val prefs = getSharedPreferences("fifa22_pad", MODE_PRIVATE)
        pcIp = prefs.getString("ip", "192.168.1.15") ?: "192.168.1.15"
        pcPin = prefs.getString("pin", "") ?: ""
        udpSocket = DatagramSocket()

        findViewById<Button>(R.id.btnConnect).setOnClickListener { showConnectionDialog() }
        btnPreset.setOnClickListener { togglePreset() }

        // Left Analog Stick (smooth multi-touch)
        findViewById<JoystickView>(R.id.leftStick).onMove = { x, y ->
            sendPacket(JSONObject().put("cmd", "stick").put("which", "left").put("x", x).put("y", y))
        }

        // Hold & Release FIFA 22 buttons
        bindHoldButton(R.id.btnA, "pass")
        bindHoldButton(R.id.btnB, "shoot")
        bindHoldButton(R.id.btnX, "lob")
        bindHoldButton(R.id.btnY, "through")
        bindHoldButton(R.id.btnR2, "sprint")
        bindHoldButton(R.id.btnR1, "finesse")
        bindHoldButton(R.id.btnL1, "chip")
        bindHoldButton(R.id.btnL2, "jockey")
        bindHoldButton(R.id.btnPause, "pause")
        bindHoldButton(R.id.btnSkillUp, "skill_up")
        bindHoldButton(R.id.btnSkillDown, "skill_down")
        bindHoldButton(R.id.btnSkillLeft, "skill_left")
        bindHoldButton(R.id.btnSkillRight, "skill_right")
    }

    @SuppressLint("ClickableViewAccessibility")
    private fun bindHoldButton(viewId: Int, btnName: String) {
        findViewById<View>(viewId).setOnTouchListener { v, event ->
            when (event.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    v.isPressed = true
                    sendPacket(JSONObject().put("cmd", "btn").put("name", btnName).put("down", true))
                }
                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                    v.isPressed = false
                    sendPacket(JSONObject().put("cmd", "btn").put("name", btnName).put("down", false))
                }
            }
            true
        }
    }

    private fun togglePreset() {
        preset = if (preset == "classic") "alternate" else "classic"
        btnPreset.text = if (preset == "classic") "Classic" else "Alternate"
        btnB.text = if (preset == "classic") "B
Shoot" else "B
Lob"
        btnX.text = if (preset == "classic") "X
Lob" else "X
Shoot"
        sendPacket(JSONObject().put("cmd", "preset").put("value", preset))
    }

    private fun showConnectionDialog() {
        val options = arrayOf("Wi-Fi Low-Latency (UDP)", "Bluetooth (Paired Windows PC)")
        AlertDialog.Builder(this)
            .setTitle("Connection Mode")
            .setItems(options) { _, which ->
                if (which == 0) showWifiDialog() else pickBluetoothDevice()
            }
            .show()
    }

    private fun showWifiDialog() {
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(40, 20, 40, 10)
        }
        val ipInput = EditText(this).apply {
            hint = "Windows PC IP (e.g. 192.168.1.15)"
            setText(pcIp)
        }
        val pinInput = EditText(this).apply {
            hint = "4-digit PC PIN"
            setText(pcPin)
        }
        box.addView(ipInput)
        box.addView(pinInput)

        AlertDialog.Builder(this)
            .setTitle("Wi-Fi UDP Settings")
            .setView(box)
            .setPositiveButton("Connect") { _, _ ->
                pcIp = ipInput.text.toString().trim()
                pcPin = pinInput.text.toString().trim()
                getSharedPreferences("fifa22_pad", MODE_PRIVATE).edit()
                    .putString("ip", pcIp)
                    .putString("pin", pcPin)
                    .apply()
                useBluetooth = false
                tvStatus.text = "Wi-Fi: $pcIp"
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun hasBtPermission(): Boolean {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            return ContextCompat.checkSelfPermission(this, Manifest.permission.BLUETOOTH_CONNECT) ==
                PackageManager.PERMISSION_GRANTED
        }
        return true
    }

    @SuppressLint("MissingPermission")
    private fun pickBluetoothDevice() {
        if (!hasBtPermission()) {
            ActivityCompat.requestPermissions(
                this,
                arrayOf(Manifest.permission.BLUETOOTH_CONNECT, Manifest.permission.BLUETOOTH_SCAN),
                201
            )
            return
        }
        val manager = getSystemService(BLUETOOTH_SERVICE) as BluetoothManager
        val adapter: BluetoothAdapter? = manager.adapter
        if (adapter == null || !adapter.isEnabled) {
            Toast.makeText(this, "Turn ON Bluetooth first", Toast.LENGTH_SHORT).show()
            return
        }
        val paired = adapter.bondedDevices.toList()
        if (paired.isEmpty()) {
            Toast.makeText(this, "Pair your Windows PC in Bluetooth settings first", Toast.LENGTH_LONG).show()
            return
        }
        val labels = paired.map { "${it.name ?: "PC"} (${it.address})" }.toTypedArray()
        AlertDialog.Builder(this)
            .setTitle("Select Windows PC")
            .setItems(labels) { _, which -> connectBluetooth(paired[which]) }
            .show()
    }

    @SuppressLint("MissingPermission")
    private fun connectBluetooth(device: BluetoothDevice) {
        tvStatus.text = "BT Connecting..."
        executor.execute {
            try {
                btSocket?.close()
                val sock: BluetoothSocket = try {
                    val m = device.javaClass.getMethod("createRfcommSocket", Int::class.javaPrimitiveType)
                    m.invoke(device, 4) as BluetoothSocket
                } catch (_: Exception) {
                    device.createRfcommSocketToServiceRecord(sppUuid)
                }
                sock.connect()
                btSocket = sock
                btOut = sock.outputStream
                useBluetooth = true
                runOnUiThread { tvStatus.text = "BT Connected" }
            } catch (e: Exception) {
                runOnUiThread {
                    tvStatus.text = "BT Failed"
                    Toast.makeText(this, "Bluetooth failed: ${e.message}", Toast.LENGTH_LONG).show()
                }
            }
        }
    }

    private fun sendPacket(payload: JSONObject) {
        payload.put("pin", pcPin)
        executor.execute {
            if (useBluetooth) {
                try {
                    val out = btOut ?: return@execute
                    out.write((payload.toString() + "
").toByteArray(Charsets.UTF_8))
                    out.flush()
                } catch (_: Exception) {
                    runOnUiThread { tvStatus.text = "BT Lost" }
                }
            } else {
                try {
                    val bytes = payload.toString().toByteArray(Charsets.UTF_8)
                    val addr = InetAddress.getByName(pcIp)
                    val pkt = DatagramPacket(bytes, bytes.size, addr, 8766)
                    udpSocket?.send(pkt)
                } catch (_: Exception) {
                    // Ignore transient UDP packet drops
                }
            }
        }
    }

    override fun onDestroy() {
        super.onDestroy()
        try { btSocket?.close() } catch (_: Exception) {}
        try { udpSocket?.close() } catch (_: Exception) {}
        executor.shutdownNow()
    }
}
