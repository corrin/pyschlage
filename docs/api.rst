API Reference
=============


Main API
--------

The main entry-point into pyschlage is through the
:class:`pyschlage.Schlage <pyschlage.Schlage>` object.
From there you can access the locks associated with a
Schlage account, and interact with them directly.

.. autoclass:: pyschlage.Schlage
   :members:
   :special-members: __init__


Authentication
--------------

Creating a :class:`Schlage <pyschlage.Schlage>`
object first requires creating an authentication and
transport object, which is encapsulated in the
:class:`pyschlage.Auth <pyschlage.Auth>` object.

.. autoclass:: pyschlage.Auth
   :members:
   :special-members: __init__


Locks
-----

The :class:`Schlage <pyschlage.Schlage>` object
provides access to :class:`Lock <pyschlage.lock.Lock>`
objects. Each instance of a :class:`Lock <pyschlage.lock.Lock>`
itself can fetch additional data such as
:class:`access codes <pyschlage.code.AccessCode>` and
:class:`log entries <pyschlage.log.LockLog>`.

.. autoclass:: pyschlage.lock.Lock
   :members:
   :undoc-members:
   :inherited-members:

.. autoclass:: pyschlage.lock.LockStateMetadata
   :members:
   :undoc-members:

.. autoclass:: pyschlage.lock.SupportedFeatures
   :members:
   :undoc-members:

.. autoclass:: pyschlage.code.AccessCode
   :members:
   :undoc-members:

.. autoclass:: pyschlage.code.RecurringSchedule
   :members:
   :undoc-members:

.. autoclass:: pyschlage.code.MultiRecurringSchedule
   :members:
   :undoc-members:

.. autoclass:: pyschlage.code.TemporarySchedule
   :members:
   :undoc-members:

.. autoclass:: pyschlage.code.DaysOfWeek
   :members:
   :undoc-members:

.. autoclass:: pyschlage.log.LockLog
   :members:
   :undoc-members:


Device attributes
-----------------

Several :class:`Lock <pyschlage.lock.Lock>` attributes are reported as
enumerations. Values the lock reports that are not listed here are mapped
to ``UNKNOWN``.

.. autoclass:: pyschlage.device.DeviceType
   :members:
   :undoc-members:

.. autoclass:: pyschlage.device.AlarmMode
   :members:
   :undoc-members:

.. autoclass:: pyschlage.device.BatteryState
   :members:
   :undoc-members:

.. autoclass:: pyschlage.device.LockState
   :members:
   :undoc-members:

.. autoclass:: pyschlage.device.DoorState
   :members:
   :undoc-members:

.. autoclass:: pyschlage.device.OperatingMode
   :members:
   :undoc-members:


Users
-----

The :class:`Schlage <pyschlage.Schlage>` object's
:meth:`users() <pyschlage.Schlage.users>` method, as well as the
:attr:`Lock.users <pyschlage.lock.Lock.users>` attribute, return
:class:`User <pyschlage.user.User>` objects.

.. autoclass:: pyschlage.user.User
   :members:
   :undoc-members:


Asynchronous API
----------------

:mod:`pyschlage.aio` is an asynchronous equivalent of the API above, for
callers running inside an event loop. It is a separate surface rather than a
replacement: the synchronous API is unchanged and both are supported.

It differs in shape as well as in being awaitable. The models are immutable
snapshots that only hold state, and the
:class:`Schlage <pyschlage.aio.Schlage>` client owns every request; a method
that changes a lock returns the updated snapshot rather than modifying the one
it was given. Two snapshots describing the same state compare equal, so a
caller can cheaply tell whether anything changed.

.. code-block:: python

    import pyschlage.aio

    async with pyschlage.aio.connect("username", "password") as schlage:
        locks = await schlage.get_locks()
        locked = await schlage.set_locked(locks[0], True)

.. autoclass:: pyschlage.aio.Schlage
   :members:
   :special-members: __init__

.. autofunction:: pyschlage.aio.connect

.. autoclass:: pyschlage.aio.Lock
   :members:
   :undoc-members:

.. autoclass:: pyschlage.aio.AccessCode
   :members:
   :undoc-members:

.. autoclass:: pyschlage.aio.NewAccessCode
   :members:
   :undoc-members:

Lock writes go through a :class:`LockBackend <pyschlage.aio.LockBackend>`,
which is how the library reaches a lock to change it. The cloud service is one
way; a direct Bluetooth LE connection will be another. Both take and return
snapshots, so a caller cannot tell from the result which way it went. Only the
operations every backend can carry out live there — access codes, logs, users
and notifications are cloud-only and stay on
:class:`Schlage <pyschlage.aio.Schlage>`.

.. autoclass:: pyschlage.aio.LockBackend
   :members:

.. autoclass:: pyschlage.aio.CloudBackend
   :members:
   :special-members: __init__

.. autoclass:: pyschlage.aio.Setting
   :members:
   :undoc-members:

The network seam is a :class:`Transport <pyschlage.aio.Transport>`. Supply an
implementation of it to :meth:`Schlage.from_transport
<pyschlage.aio.Schlage.from_transport>` to reach the service some other way,
or to stub out HTTP entirely in tests.

.. autoclass:: pyschlage.aio.Transport
   :members:

.. autoclass:: pyschlage.aio.AiohttpTransport
   :members:
   :special-members: __init__


Bluetooth LE
------------

.. note::

   Discovery, session setup, reads, lock and unlock commands were tested
   on a BE489WB and a BE499WB2. Local pairing, ownership confirmation and
   a subsequent state read were tested on a Sense BE479.

   No lock requested a freshly minted Cloud Access Token during testing.
   The Bluetooth backend does not implement access codes or logs.
   A lock may refuse a connection immediately after an authorized session.

Schlage locks use Google's uWeave protocol over Bluetooth LE. Session
credentials can be issued by the cloud service or obtained during local
pairing. See ``PROTOCOL.md`` for the wire format.

.. automodule:: pyschlage.ble
   :no-members:

Cloud credentials
~~~~~~~~~~~~~~~~~

:func:`pyschlage.ble.find_lock` scans for a lock and
:func:`pyschlage.ble.connect` connects to it, runs the session handshake and
yields a :class:`BleBackend <pyschlage.ble.BleBackend>`, which is a
:class:`LockBackend <pyschlage.aio.LockBackend>` like any other. It needs the
lock's ``SAT`` and ``CAT`` tokens, which come from the cloud service as hex.

.. code-block:: python

    import pyschlage.ble

    device = await pyschlage.ble.find_lock(lock)
    async with pyschlage.ble.connect(
        device, sat=sat, cat=cat, user_id=schlage.user_id
    ) as ble:
        locked = await ble.set_locked(lock, True)

Local pairing on a Sense BE479
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

An unpaired Sense BE479 can be commissioned with its six-digit programming
code. No Schlage account is required. Pairing and ownership claim use
separate connections, so a fresh channel must be opened on each call.

In this example, ``device`` is a Bleak device or Bluetooth address.
``load()`` and ``save(checkpoint)`` are async callbacks for that lock.
Each checkpoint must be stored privately and atomically before ``save``
returns. Only one setup operation may run per lock.

.. code-block:: python

    from contextlib import asynccontextmanager

    from bleak import BleakClient
    from pyschlage.ble import AuthMode, GattChannel, Session, commission

    @asynccontextmanager
    async def open_channel(device):
        async with BleakClient(device) as client:
            channel = GattChannel(client)
            await channel.start()
            yield channel

    async def setup(device, load, save, programming_code=None):
        def new_channel():
            return open_channel(device)

        saved = await load()
        if saved is None:
            return await commission(new_channel, save, programming_code=programming_code)
        if saved.stage == "paired":
            return await commission(new_channel, save, saved=saved)
        if saved.stage == "ready":
            return saved
        raise RuntimeError("Check ownership before repeating setup")

    async def read_state(device, owner):
        async with open_channel(device) as channel:
            session = Session(channel)
            await session.open(owner.sat, owner.cat, auth_mode=AuthMode.PAIRING)
            return await session.read_lock_state()

The programming code is required only for the first call. A ``paired``
checkpoint allows the ownership claim to be resumed. A ``ready`` checkpoint
contains the credentials needed by ``read_state``.

If the lock reports an error, its code is available on ``UWeaveError.code``.
After an error or timeout, reload the checkpoint. A ``pairing`` or ``claiming``
checkpoint means that the result of the write was not saved. Neither
operation can safely be repeated on that evidence alone.

.. autofunction:: pyschlage.ble.commission

.. autoclass:: pyschlage.ble.Pairing
   :members:

Bluetooth connection and session API
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. autofunction:: pyschlage.ble.connect

.. autoclass:: pyschlage.ble.AuthMode
   :members:
   :undoc-members:

.. autofunction:: pyschlage.ble.find_lock

.. autofunction:: pyschlage.ble.discover

.. autofunction:: pyschlage.ble.matches

.. autofunction:: pyschlage.ble.advertised_mac

.. autofunction:: pyschlage.ble.advertised_name

.. autoclass:: pyschlage.ble.BleBackend
   :members:
   :special-members: __init__

.. autoclass:: pyschlage.ble.Session
   :members:
   :special-members: __init__

.. autoclass:: pyschlage.ble.GattChannel
   :members:
   :special-members: __init__


Exceptions
----------

.. automodule:: pyschlage.exceptions
   :members:
   :undoc-members:

.. toctree::
   :maxdepth: 2
   :caption: Contents:
