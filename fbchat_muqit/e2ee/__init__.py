# Copyright (C) 2024 Muhammad MuQiT
# Author: Muhammad MuQiT
# SPDX-License-Identifier: GPL-3.0-or-later
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""End-to-end encryption support for fbchat-muqit.

Offline Signal primitives live under :mod:`fbchat_muqit.e2ee.signal`; the
Messenger integration (connection, lifecycle, receive/send) is built on top.

For applications the entry point is :class:`fbchat_muqit.e2ee.session.E2EESession`
(reachable as ``client.messenger.e2ee_session()``): it owns the key store, first-run
device registration, the Noise connection, the automatic device lifecycle and
the receive loop.
"""
